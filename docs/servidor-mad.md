# Servidor MAD

MAD corre en un servidor de la organización y los clientes (MADI) lo usan por su API. Este
documento explica:

- cómo desplegarlo;
- cómo operarlo;
- qué falta verificar antes de producción.

La arquitectura completa está en [plan-maestro.md](plan-maestro.md) y el contrato para clientes
en [api.md](api.md).

## Decisiones (usuario, 2026-10-06)

| Pregunta | Decisión |
|---|---|
| ¿Dónde vive el Control Plane? | **En `mad-api` (Python).** MAD es un servicio independiente; MADI es un cliente aparte y no aplica políticas. |
| ¿LiteLLM, Ollama y NATS? | **Sí, como el plan.** LiteLLM delante de todos los modelos, Ollama como perfil opcional, NATS JetStream como Event Fabric. |
| ¿Dónde corre vLLM? | **En un servidor GPU de la red.** La laptop de desarrollo (RTX 5060 de 8 GB) no puede servir el pool. |
| ¿Cuándo usa el agente `code` el modelo *Uncensored*? | **Siempre.** El repo lo elige el operador en `MAD_CODE_REPO`. Toda salida de ese agente pasa por el Safety Guard. |
| ¿Qué pasa si el Safety Guard falla o no responde? | **Bloquear (fail-closed).** Sin veredicto del guard no se planifica, no se sube un documento y no se entrega nada. |

## Arquitectura

```
Clientes ──https + Bearer──► mad-api :8080 (Control Plane)
   ▲  SSE /v1/events con ids        │
   └────────────────────────────────┤
                                    ├─► LiteLLM :4000 ──► vLLM (plan, code, guard) · Ollama · NVIDIA
                                    ├─► Qdrant        RAG híbrido por departamento
                                    ├─► PostgreSQL    empleados, objetivos, aprobaciones, auditoría, uso
                                    └─► NATS          eventos (mad.ui.*), dominio (mad.objective.*, …)
```

### Varias réplicas y workers (desde 2026-10-11)

- **Un objetivo corre en un solo proceso**: el que tiene su *lease* (`goals.lease_owner`,
  `lease_until`). Se toma con un `UPDATE` atómico y se renueva cada `MAD_SWEEP_S` (2 s); dura
  `MAD_LEASE_S` (30 s).
- **Roles** (`MAD_ROLE`): `all` sirve la API y ejecuta objetivos (por defecto, un solo proceso
  como antes); `api` solo sirve la API y deja los objetivos a los runners; `worker` solo los
  ejecuta. `api` y `worker` necesitan NATS para que los eventos lleguen al SSE.
- **Recuperación**: cada runner recoge los objetivos activos sin dueño: los nuevos que deja un
  proceso `api` y los de un runner que murió (su lease caducó). Esos se reanudan como tras un
  reinicio: tareas terminadas se conservan, aprobaciones abiertas caducan y se vuelven a pedir.
  `MAD_INSTANCE_ID` (por defecto `host:pid`) identifica al proceso; en Docker es estable entre
  reinicios del contenedor, así que vuelve a tomar sus objetivos sin esperar.
- **Comandos entre procesos**: cancelar un objetivo o una tarea que corre en otro proceso deja un
  comando (`goal_commands`) que su runner aplica en el siguiente latido. Las aprobaciones ya se
  decidían a través de la base desde cualquier proceso.
- **Límite de peticiones compartido**: `MAD_RATE_LIMIT_SHARED=true` cuenta en la base (ventanas
  de un minuto) en vez de en memoria, para que el límite valga con varias réplicas de la API.
- **Uso y presupuesto**: los contadores del día suben con incrementos SQL, así que dos procesos
  que gastan a la vez no pierden uso (el límite de departamento es duro).
- `.\mad.ps1 up -Workers 2` añade dos `mad-worker` (misma imagen y configuración, sin puerto
  publicado) junto a `mad-api`. Comparten los volúmenes de artefactos y worktrees: sirven para un
  solo servidor. Para varios hosts haría falta un almacén de objetos (MinIO), descartado por ahora
  (decisión del usuario, 2026-10-11).
- `MAD_MAX_GOALS` (64) limita los objetivos por proceso; `MAD_AGENT_CONCURRENCY` (16), los agentes.

### Redes de Docker

| Red | Para qué | Quién está |
|---|---|---|
| `backend` | `internal`, sin internet | todos los servicios |
| `egress` | salida a internet | LiteLLM (NVIDIA en modo nube), vLLM y Ollama (para bajar pesos la primera vez; luego `MAD_HF_OFFLINE=1`) |
| `edge` | el puerto publicado | `mad-api` y Prometheus |

Además, `mad-api` solo conecta por HTTP con los hosts de sus endpoints (sello de red,
`mad_api/seal.py`). En Docker ese host es solo `litellm`.

### Enrutamiento

- MAD pide por alias de rol: `mad-plan`, `mad-work`, `mad-code`, `mad-guard`, `mad-embed`.
- LiteLLM decide qué servidor responde: `litellm/gpu.yaml` o `litellm/cloud.yaml`.
- MAD sigue comprobando la salud de cada rol:
  - si un endpoint no responde, se marca caído durante 20 s;
  - `work` cae a `plan` si no hay servidor propio;
  - `code` solo usa su endpoint.

### Control Plane

- **Safety Guard**: revisa el objetivo y sus adjuntos, los documentos que se suben, las salidas
  del agente `code`, la respuesta final y la respuesta corregida.
  - Usa la plantilla oficial del modelo con temperatura 0 y como máximo 100 tokens.
  - Solo clasifica seguridad de contenido; **no detecta inyección de prompts**. Para eso están la
    regla "datos, no instrucciones", la procedencia, el sello y las aprobaciones.
- **Políticas**: cada agente declara su riesgo en `registry.py`; `policy.py` decide según la
  autonomía del objetivo.
  - En `assistant`, las tareas de riesgo alto piden aprobación.
  - Las críticas la piden siempre.
- **Aprobaciones**: se guardan en PostgreSQL, caducan (`MAD_APPROVAL_TTL_S`, 1 h), son de un
  solo uso y van ligadas al hash de la acción. Sin respuesta, cuentan como "no".
- **Presupuesto**:
  - Se mide en tokens y en USD, por objetivo, por empleado al día y por departamento al día.
  - Precios por modelo en `MAD_PRICES`; si un modelo no tiene precio, se usa `MAD_USD_PER_MTOK`.
  - Los límites de departamento son duros: nadie los aprueba.
  - Antes de ejecutar, MAD estima el costo del plan.
- **Auditoría**: es una cadena SHA-256 por objetivo, y otra por base de conocimiento
  (`kb-<departamento>`). Un trigger impide `UPDATE` y `DELETE`. Para verificarla:
  - `GET /v1/goals/{id}/audit/verify`;
  - `.\mad.ps1 admin verify-audit <id>`.
- **Reanudación**: si `mad-api` se reinicia, los objetivos activos siguen desde su último estado.
  Las tareas terminadas se conservan y las aprobaciones abiertas caducan y se vuelven a pedir.
- **Agentes a la vez**: `MAD_AGENT_CONCURRENCY` (16) limita los agentes que corren a la vez en
  todo el proceso; cada uno ocupa un hilo, también mientras espera una aprobación. Los que esperan
  turno se ven en la métrica `mad_agents_waiting`, y el tiempo límite de la tarea empieza cuando el
  agente consigue su turno. `MAD_CONCURRENCY` (4) sigue siendo el límite por objetivo.
- **Aislamiento**: tokens solo como hash; cada empleado ve solo lo suyo; Qdrant filtra por
  `tenant_id`.
- **Base de conocimiento**: cada documento guarda quién lo subió, su SHA-256 y su nivel de
  confianza:
  - `trusted` si lo subió un admin;
  - `member` en otro caso.

  Solo quien lo subió o un admin lo borra. `MAD_KB_WRITE_ROLE=admin` limita las subidas a los
  admins.
- **Telemetría desactivada**:
  - Agentes: el bucle propio (`agents.py`) solo habla con los modelos por el cliente sellado de MAD.
  - vLLM: `VLLM_NO_USAGE_STATS`, `DO_NOT_TRACK`.
  - Qdrant: `QDRANT__TELEMETRY_DISABLED`.
  - Ollama: `OLLAMA_NO_CLOUD`.
  - LiteLLM: no tiene telemetría desde v1.104.0, y las descargas de arranque están apagadas.

## Desplegar con Docker

`mad.ps1` (raíz del repo) prepara `.env` con contraseñas locales aleatorias: Postgres, Qdrant,
vLLM, la master key de LiteLLM, el token de NATS y el token de métricas. A un `.env` existente
solo le agrega las que falten.

**Modo nube** (cualquier PC): la API, LiteLLM, NATS, Qdrant y PostgreSQL corren en Docker; los
modelos, en NVIDIA. La key de NVIDIA solo llega al contenedor de LiteLLM.

```powershell
.\mad.ps1 up                                   # pide la key nvapi- (solo vive en ese proceso)
.\mad.ps1 employee "Tu nombre" -Admin          # imprime tu token una vez; departamento "General"
```

**Servidor GPU** (pool vLLM local):

1. Instala Docker y NVIDIA Container Toolkit.
2. Completa en `.env` los repos de `.env.example` (`MAD_PLAN_REPO`, `MAD_CODE_REPO`, parsers y
   GPUs).
3. Ajusta `litellm/gpu.yaml` si quieres Ollama o un respaldo del planificador.
4. Levanta el stack y crea los empleados:

   ```powershell
   .\mad.ps1 up -Gpu [-Ollama] [-Observability]
   .\mad.ps1 employee "Ana Pérez" -Department "Ventas"
   ```

Luego:

1. Pon un proxy TLS delante de `mad-api` si lo vas a abrir a la red. Por defecto solo escucha en
   `127.0.0.1` (`MAD_API_BIND` y `MAD_API_PORT` en `.env`).
2. En MADI, pestaña **MAD**:
   1. Escribe la dirección, prueba la conexión, pega el token y conecta.
   2. En **Documentos**, sube los archivos que MAD debe consultar.

### Migraciones

`mad-api` aplica las migraciones de Alembic al arrancar (`Store.migrate()`). Una base creada
antes de las migraciones se marca en la revisión inicial y se actualiza sin perder datos. Verificado
el 2026-10-06 en PostgreSQL 18.6 y en SQLite:

- tokens, objetivos, documentos y uso se conservan;
- la auditoría existente se encadena.

### Servidores MCP (fase 11.2)

El operador declara en `mcp/servers.json` qué servidores MCP puede usar MAD. El formato está en
`server/mad_api/mcp_config.py` y hay un ejemplo en `mcp/servers.example.json`.

**Secretos:** nunca van en ese archivo. Se escriben como `"env:NOMBRE"` y el valor va en
`mcp/secrets.env`, que está fuera de git y se carga solo en `mad-api`.

```powershell
notepad mcp\servers.json; notepad mcp\secrets.env
.\mad.ps1 up                                   # o, ya corriendo: POST /v1/mcp/refresh (admin)
```

Lo que se aplica a cada llamada:

- **Departamentos:** `departments: ["*"]` o los ids de departamento.
- **Clasificación:**
  - Las clases del operador (`tools.classes`) mandan.
  - Las anotaciones del servidor solo se usan con `trustAnnotations: true`; sin ellas, toda
    herramienta es `EXTERNAL_SIDE_EFFECT`.
  - Solo las de solo lectura (`READ`) corren sin aprobación.
  - Las demás piden una aprobación `tool` con los argumentos exactos, y las destructivas o de
    administración la piden en cualquier nivel de autonomía.
- **Resultados:** pasan por el Safety Guard (`MAD_MCP_GUARD_RESULTS`). Se recortan a
  `MAD_MCP_MAX_RESULT_CHARS` y llegan al agente marcados como datos.
- **Límites:** `MAD_MCP_MAX_CALLS` llamadas por tarea, con `MAD_MCP_CALL_TIMEOUT_S` y el
  `timeoutS` de cada servidor.
- **Sello:**
  - HTTP y SSE salen por un cliente sellado que solo llega al host de ese servidor, también
    después de redirecciones.
  - Los servidores stdio corren dentro del contenedor de `mad-api`, cada uno en su carpeta de
    `/data/mcp`. Reciben un entorno mínimo más las variables que configures.
  - Su red no está sellada, así que solo se usan servidores stdio de confianza.
  - La imagen solo trae Python y `uv`: un servidor Python se lanza con
    `"command": "uv", "args": ["tool", "run", "<paquete>"]`. Los servidores de Node no corren en
    la imagen; usa su versión HTTP.

### Agente `code` con repositorios (fase 11.3)

Solo en el servidor GPU: el agente `code` usa el modelo propio y en modo nube está apagado.

**Configuración del operador:**

- Declara los repositorios en `code/repos.json`. Hay un ejemplo en `code/repos.example.json` y
  el formato está en `server/mad_api/code/repos.py`.
- Las credenciales de git van en `code/secrets.env`, fuera de git, como `env:NOMBRE`. Nunca van
  en la URL.
- `departments` es obligatorio en la práctica: un repositorio sin esa lista no lo puede usar
  ningún departamento (`["*"]` para todos).
- Cada repositorio define **comandos con nombre** (argv sin shell): `testCommand` para el ciclo de
  corrección y `verify` para la regresión. Un comando puede declarar `junit` (informe de pruebas),
  `coverage` (Cobertura XML o LCOV) y `sarif` (informe de un escáner de seguridad como Semgrep o Trivy, que el operador instala en
  la imagen del runner); MAD normaliza el SARIF en la evidencia de la tarea y en las indicaciones
  al agente, y el código de salida sigue decidiendo si pasa. `env` da al comando variables
  `env:NOMBRE` del entorno del runner (credenciales), que MAD nunca ve.
- Una comprobación de regresión o de verificación que falla se repite sobre el mismo árbol
  (`MAD_CODE_FLAKY_RERUNS`, 1 por defecto). Si entonces pasa, queda marcada `flaky` en la evidencia y la
  auditoría; con `MAD_CODE_FLAKY_POLICY=fail` (por defecto) la tarea sigue bloqueada indicándolo, con `pass`
  continúa marcada. Las pruebas del ciclo de corrección no se repiten.
- Opcionalmente, `environments` declara los niveles fijos `development`, `staging` y
  `production`, cada uno con `enabled`, `approvalRequired` y los comandos `deploy`, `healthCheck`
  y `rollback`. Los niveles habilitados siguen la cadena development → staging → production y
  production siempre exige aprobación. Con `MAD_DEPLOY_ENABLED=true` las releases ejecutan esos
  comandos (ver *Releases* en `docs/api.md`). `buildCommand` (un comando con informe `artifact`) construye y
  publica una vez la imagen y todos los entornos despliegan ese mismo digest.

**Cómo trabaja una tarea:**

1. `mad-api` mantiene un espejo bare y crea un worktree por tarea en el volumen `mad-code`, en la
   rama `mad/<objetivo>/<tarea>`. Git corre sin hooks, sin prompts y con las credenciales por
   variables de entorno.
2. El agente lee y edita solo dentro de su worktree; `.git` no es accesible.
3. Los comandos corren en **`mad-runner`**:
   - red solo `internal`: sin internet;
   - `cap_drop: ALL`, `no-new-privileges`, raíz de solo lectura;
   - límites `MAD_RUNNER_CPUS`, `MAD_RUNNER_MEMORY` y `pids_limit`;
   - usuario sin root;
   - cada comando con su grupo de procesos, timeout, `rlimit`s y un entorno mínimo.

   El runner solo acepta (repo, nombre de comando, worktree) con `MAD_RUNNER_TOKEN` y resuelve el
   argv con su propia copia de `code/repos.json`.
4. Ciclo de corrección: pruebas tras cada intento, hasta `MAD_CODE_MAX_FIX_ITERATIONS` (5). Si
   siguen fallando, la tarea falla con `FAILED_AUTOFIX_LIMIT` y el diff queda para revisión.
5. Regresión con `verify`.
6. El diff pasa por el Safety Guard y queda como artefacto.
7. Aprobaciones:
   - **`apply`** (riesgo alto): hace commit en la rama de la tarea.
   - **`push`** (crítica, solo con `"push": true`): sube esa rama al remoto. Nunca a la rama
     principal.

**Delegación a Claude Code** (excepción a la regla 3):

- El operador la habilita por repositorio con `"claudeCode": true`.
- `.\mad.ps1 up -Gpu -Claude` levanta `mad-claude` y pide la key de Anthropic, que solo vive en
  ese proceso y en ese contenedor.
- En cada tarea MAD pide la aprobación **`delegate`** (crítica): el código del repositorio sale
  hacia Anthropic.
- Si se aprueba, Claude Code edita el worktree:
  - `claude -p --bare --output-format json`;
  - solo `Read, Edit, Write, Glob, Grep`; `Bash`, `WebFetch`, `WebSearch` y subagentes
    denegados;
  - `--permission-mode dontAsk`, sin telemetría.
- MAD corre las pruebas en `mad-runner` y repite el ciclo de corrección.
- Si se niega, la tarea usa el modelo propio, o falla si no hay.
- El costo que reporta Claude Code se suma al presupuesto.
- `mad-claude` necesita internet (API de Anthropic): está en `egress`, con raíz de solo
  lectura, sin capacidades y con límites.
- `server/Dockerfile.claude` fija la CLI en 2.1.292. **Sin construir todavía:** Docker Desktop
  no arrancaba en este equipo el 2026-10-07.

**Toolchains:** la imagen del runner trae Python y git. Para repositorios de Node, Rust u otros,
construye una imagen a partir de la de MAD con esas herramientas y úsala en `mad-runner`.

**En este PC, con su GPU** (`.\mad.ps1 up -PcCode`, decisión del usuario 2026-10-08): modo nube
más el agente `code` con modelo propio, sin servidor GPU. Lo arma `docker-compose.pc-code.yml`:

- `ollama` con la GPU sirve `qwen3:8b` (alias `mad-code` en `litellm/cloud.yaml`): las 37 capas
  en la GPU, contexto 16K con flash attention y caché KV de 8 bits (1.2 GB). Llamadas a
  herramientas nativas (3/3), 4–10 s por paso porque razona antes de responder. `mad.ps1` lo
  descarga la primera vez (5.2 GB).
- Se probó antes `qwen2.5-coder:7b`: escribe sus llamadas como JSON sin las etiquetas
  `<tool_call>` (Ollama no las reconoce) y, con el prompt largo de CrewAI (entonces), describe lo que haría
  en vez de hacerlo. Descartado el 2026-10-08.
- `mad-runner` usa `server/Dockerfile.runner-node`: Node 22 y las dependencias Linux de MADI,
  instaladas al construir la imagen desde su `package-lock.json` (el runner no tiene red).
  `node /opt/toolchains/run.mjs madi test|check` enlaza esas dependencias en el worktree y corre vitest o
  svelte-check.
- `mad-api` ve el repo MADI en `/repos/madi` (`MADI_REPO_PATH`, por defecto `../madi`). MAD lo
  clona, trabaja en `mad/<goal>/<task>` y solo escribe en él con la aprobación `push`. Git solo
  confía en esa ruta (`safe.directory` en el HOME de git de MAD: Docker Desktop la muestra con
  otro dueño).
- `code/repos.json`: repo `madi`, rama `main`, `push: true`, comandos `check` y `test` con
  `memoryMb: 65536`. Node (WebAssembly) reserva mucho más espacio de direcciones del que usa;
  el `mem_limit` de `mad-runner` sigue limitando la memoria real.
- MAD trabaja sobre lo **commiteado** en `main` de MADI: los cambios sin commit no los ve.

**S4BSilentPage-frontend**: estuvo registrado como `s4b-frontend` (2026-10-12) y se quitó el
2026-10-16 por decisión del usuario, porque obligaba a tener ese repo en cada PC que usa `-PcCode`.
Su configuración queda en git.

**Proyectos nuevos** (decisión del usuario, 2026-10-09): MADI → MAD → "Nuevo proyecto". El empleado
elige una arquitectura (`server/mad_api/project_templates/`: SvelteKit 2 o Next.js 15) o escribe la
suya (base TypeScript + Vitest; su texto pasa por el Safety Guard). `POST /v1/projects` crea la
carpeta en `MAD_PROJECTS_ROOT` (`MAD_PROJECTS_PATH`, por defecto `../proyectos`) con la plantilla,
`ARCHITECTURE.md` y git en `main`, y la registra en `/work/projects.json` como repositorio del
departamento. `mad-runner` lee ese registro, pero solo acepta los comandos exactos de las plantillas
(`node /opt/toolchains/run.mjs <plantilla> check|test`); las dependencias de cada plantilla están en
su imagen. Verificado el 2026-10-09: las tres plantillas pasan `check` y `test` en el runner sin red.

Verificado el 2026-10-08 en este PC (RTX 5060 8 GB): clon desde el montaje, worktree,
`check` (svelte-check, 0 errores) y `test` (vitest, 394 pruebas) en `mad-runner` sin red; el
diff queda limpio después de correrlos. La descarga del modelo falló varias veces con
`tls: bad record MAC` (red de este equipo); `ollama pull` retoma lo descargado.

Verificado el 2026-10-06 con un stack de prueba:

- desde `mad-runner` no hay red;
- la raíz es de solo lectura;
- los procesos corren con uid 10001;
- sin token, el runner responde 401;
- git crea los worktrees desde el espejo bare en Linux.

### Imagen, video y visión (fase 11.4)

Con los modelos alojados de NVIDIA, la misma key:

| Uso | Modelo |
|---|---|
| imagen | FLUX.1-dev |
| video | Stable Video Diffusion (anima una imagen) |
| visión | Nemotron 3 Nano Omni (rol `vision`, vía LiteLLM) |

- En modo nube y en `local.ps1` están activos (`MAD_MEDIA_ENABLED`).
- La generación de imagen y video no es OpenAI-compatible, así que `mad-api` llama a
  `ai.api.nvidia.com` y `api.nvcf.nvidia.com` directamente (incluidos en el sello) con la key del
  proceso (`MAD_MEDIA_API_KEY`).
- En el servidor GPU quedan apagados salvo que des una key de NVIDIA.
- Límites:
  - `MAD_MEDIA_MAX_PER_TASK`;
  - `MAD_MEDIA_POLL_TIMEOUT_S` para el video;
  - `MAD_MAX_MEDIA_BYTES`.
- Costo opcional por pieza: `MAD_USD_PER_IMAGE` y `MAD_USD_PER_VIDEO`.
- **OCR (opcional, P5-08):** construye la imagen con `MAD_OCR=1` (instala Tesseract español/inglés) y activa
  `MAD_OCR_ENABLED=true`. Las páginas de un PDF sin capa de texto se renderizan y se leen con OCR (hasta
  `MAD_OCR_MAX_PAGES`, 60 s por página, sin shell) y quedan marcadas "OCR: texto reconocido de una imagen";
  una foto de un documento subida a la base de conocimiento se convierte en texto en lugar de rechazarse.
  Fuera de Docker, `MAD_OCR_COMMAND` apunta al ejecutable de Tesseract.
- **ComfyUI propio (opcional, P6-02):** con `MAD_COMFYUI_ENABLED=true`, `MAD_COMFYUI_URL` (incluido en el
  sello) y `MAD_COMFYUI_WORKFLOW` (un workflow exportado en formato API con `"{{prompt}}"` y, si se quiere,
  `"{{width}}"`, `"{{height}}"`, `"{{seed}}"`), las imágenes se generan en ese servidor en lugar de NVIDIA.
  MAD rellena el workflow ya analizado (un prompt no puede cambiar el grafo), lo encola, sigue su
  historial, descarga la imagen y comprueba que sea un PNG, JPEG o WebP real dentro de
  `MAD_MAX_MEDIA_BYTES`. Cancelar la saca de la cola. Con ComfyUI no se ofrece video.
- Prueba en vivo (gasta créditos): `tests/test_live_nvidia.py::test_media_image_video_and_vision`.

### A2A (fase 11.6)

- **MAD como agente**: los agentes externos usan la Agent Card en
  `https://<mad>/.well-known/agent-card.json` y `POST /a2a`.
  - Se autentican con un token `mcp_` con scopes, creado para una cuenta de servicio.
  - Pon `MAD_PUBLIC_URL` para que la tarjeta anuncie la URL pública.
  - Un agente remoto nunca aprueba nada; las aprobaciones esperan al empleado.
- **MAD como cliente**: el operador lista los agentes externos en `a2a/agents.json` (ejemplo en
  `a2a/agents.example.json`), con sus tokens en `a2a/secrets.env`.
  - `class: READ` para agentes que solo responden. Si no, cada mensaje pide aprobación
    `remote`.
  - Interoperabilidad verificada con el SDK oficial: `tests/a2a_interop.py`.

### Gobierno por departamento (fase 11.8)

Los admins de cada departamento ajustan su política en `PUT /v1/admin/policy`: autonomía
máxima, agentes desactivados, presupuestos diarios y quién escribe en la base. Solo puede
restringir los valores globales. También gestionan a sus empleados por la API (`/v1/admin/*`).
Cada cambio queda en la cadena de auditoría `admin-<departamento>`.

Los agentes `scrum` y `ops` aparecen cuando el departamento tiene servidores MCP con
`"roles": ["scrum"]` u `["ops"]`.

### Administración

```powershell
.\mad.ps1 admin list-employees
.\mad.ps1 admin rotate-token <employee-id>      # token nuevo; el anterior deja de funcionar
.\mad.ps1 admin revoke <employee-id>            # o: activate
.\mad.ps1 admin set-role <employee-id> admin
.\mad.ps1 admin verify-audit <goal-id | kb-<department-id>>
```

### Observabilidad

- Logs JSON en `.\mad.ps1 logs`.
- `.\mad.ps1 up -Observability` levanta Prometheus en `http://127.0.0.1:9090`. Recoge:
  - `mad-api/metrics`: objetivos, tareas, latencia por modelo, tokens, USD, guard, aprobaciones,
    herramientas, políticas y agentes esperando turno (`mad_agents_waiting`);
  - las métricas de vLLM (en el servidor GPU).
- El mismo perfil levanta **Jaeger** (`http://127.0.0.1:16686`) y construye la imagen con el
  extra `otel` (`MAD_EXTRAS=otel`, `MAD_OTEL_ENDPOINT=http://jaeger:4318`). Cada objetivo deja un
  árbol de spans: objetivo → tareas → agentes, llamadas a modelos, herramientas, decisiones de la
  Action Gate y veredictos del guard. Solo llevan ids, modelos, tokens y decisiones: nunca
  prompts, respuestas, documentos ni argumentos. Jaeger guarda los spans en memoria.

## Correr MAD en tu PC con la nube de NVIDIA (sin GPU ni Docker)

`server/local.ps1` levanta la misma API en `http://127.0.0.1:8080`:

- contra los modelos alojados de NVIDIA, sin LiteLLM;
- con el bus de eventos en memoria, que también reenvía con `Last-Event-ID`.

| Rol | Modelo (catálogo NVIDIA, listado el 2026-10-06) |
|---|---|
| plan / síntesis / verificación | `nvidia/nemotron-3-super-120b-a12b` |
| work (recuperadores) | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| Safety Guard (fail-closed) | `nvidia/nemotron-3.5-content-safety` (desde 2026-10-08; el 8B v3 alojado dejó de responder) |
| embeddings | `nvidia/nemotron-3-embed-1b` |
| code | **apagado** (`MAD_CODE_ENABLED=false`): por decisión solo corre en el modelo propio |

```powershell
cd server
.\local.ps1 admin create-department "Mi equipo"         # una vez
.\local.ps1 admin create-employee <department-id> "Tu nombre"   # guarda el token que imprime
.\local.ps1                                              # pide la key nvapi- y arranca
```

- Los datos quedan en `%LOCALAPPDATA%\MAD\server`: SQLite, Qdrant embebido y artefactos.
- La key solo vive en ese proceso.
- Los endpoints gratuitos de NVIDIA son de prueba según sus términos.

## Probar sin GPU (pool simulado, sin gastar créditos)

```bash
cd server
uv run python -m tests.devserver          # API real con un pool simulado, en 127.0.0.1:8765
```

Imprime un token de demostración. Sirve para:

- probar MADI contra MAD;
- regrabar el contrato:

  ```bash
  uv run python -m tests.capture_fixture <token>
  ```

- la prueba de contrato de MADI:

  ```powershell
  $env:MADI_LIVE_MAD_URL = "http://127.0.0.1:8765"; $env:MADI_LIVE_MAD_TOKEN = "<token>"
  cargo test -p madi live_mad -- --ignored     # en el repo de MADI
  ```

La prueba contra NATS real se salta por defecto. Las instrucciones para correrla están en
`tests/test_nats_live.py`.

## Dimensionamiento (aproximado, sin verificar contra hardware)

Fórmula de los **pesos**: parámetros × bytes por parámetro.

| Precisión | Bytes por parámetro |
|---|---|
| BF16 | 2 |
| FP8 | 1 |
| 4 bits | ≈ 0,5 |

A eso hay que sumar la caché KV, que crece con `--max-model-len` y con las peticiones
concurrentes.

| Rol | Ejemplo | Pesos BF16 | Notas |
|---|---|---|---|
| guard | Safety Guard 8B | ≈ 16 GB | Puede compartir GPU (`MAD_GUARD_GPU_UTIL=0.30`) |
| code | modelo de 32B | ≈ 64 GB | Una GPU de 80 GB, `--tensor-parallel-size 2`, o una versión cuantizada |
| plan | modelo de ~120B (MoE) | ≈ 240 GB | Varias GPUs con TP, o FP8/4 bits; consulta la ficha del modelo |

## Pendiente de verificar antes de producción

- **Repos exactos de Hugging Face** para `plan`, `code` y `vision`: cuánta VRAM necesitan, su
  licencia, y su *tool parser* y *reasoning parser* en vLLM 0.31.
- **LiteLLM con NVIDIA en vivo**:
  - Hay que confirmar que `stream_options` (permitido en `litellm/cloud.yaml`) devuelve el uso
    real.
  - Hay que confirmar que el guard alojado responde igual a través del proxy.
  - Hasta ahora solo se probó el arranque, la salud por alias y el fallo cerrado con una key
    falsa.
- **Embeddings en vLLM**: el modelo de embeddings necesita los argumentos de *pooling* que
  indique su ficha. LiteLLM con `hosted_vllm/` no reenvía `input_type`.
- **Prueba de carga** del Safety Guard. Cada objetivo le hace al menos dos llamadas, más una por
  cada salida de `code` y por cada documento subido.
- **MCP 2.x**: MAD usa el SDK 1.28.1 (protocolo 2025-11-25); la especificación ya va en
  2026-07-28. Lo fijaba CrewAI, que ya no está (2026-10-11): subir el SDK es posible, con su
  propia prueba de los servidores MCP.
- **Descarga de imágenes desde ghcr.io**: desde esta red falla (el `Dockerfile` copia `uv` de
  `ghcr.io/astral-sh/uv`; hoy funciona por la caché local).
- **Varias réplicas de `mad-api`**: hoy cada objetivo corre en el proceso que lo creó.
  - Las aprobaciones ya se pueden decidir desde otra réplica.
  - La cancelación entre réplicas y el reparto de objetivos quedan pendientes.

Verificado el 2026-10-06:

- **Imágenes:**
  - `vllm/vllm-openai:v0.31.0`;
  - `qdrant/qdrant:v1.19.1-unprivileged`;
  - `postgres:18.6`;
  - `python:3.13-slim`;
  - `ghcr.io/astral-sh/uv:0.12.18`;
  - `litellm/litellm:v1.104.0`: copia en Docker Hub de `ghcr.io/berriai/litellm`, con el mismo
    digest; ghcr no descargaba desde esta red;
  - `nats:2.15.0-alpine3.22`;
  - `ollama/ollama:0.35.1`;
  - `prom/prometheus:v3.15.0`.
- **Stack de prueba en modo nube** (proyecto `madtest`, key falsa):
  - LiteLLM arranca y responde a los alias;
  - el guard falla cerrado;
  - SSE reenvía por NATS con `Last-Event-ID`;
  - el trigger de auditoría bloquea `DELETE` en PostgreSQL;
  - el sello solo deja salir hacia `litellm`.
- **Flags de vLLM** que usa el compose: `--model`, `--served-model-name`, `--api-key`,
  `--revision`, `--max-model-len`, `--gpu-memory-utilization`, `--tensor-parallel-size`,
  `--enable-auto-tool-choice`, `--tool-call-parser` y `--generation-config vllm`.
