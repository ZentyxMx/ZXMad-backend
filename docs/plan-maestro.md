# MAD — Multi-Agent Development
## Plan maestro de arquitectura e implementación

> **Versión:** 3.1 (2026-10-06)
> **Producto:** MAD, el servicio. MADI, la app de escritorio, es un cliente aparte y vive en su propio repo.
> **Objetivo:** plataforma corporativa multiagente, local-first, segura, auditable y con aprobación humana
> (HITL, *Human-in-the-Loop*).

Esta versión adapta el plan 3.0 a las decisiones del 2026-10-06:

- MAD es un **servicio independiente**: FastAPI y agentes con un bucle de herramientas propio, en Python
  (CrewAI hasta el 2026-10-11).
- MAD **es el Control Plane**.
- MADI solo lo usa por HTTP + SSE y no aplica políticas por su cuenta.

Las partes de escritorio (MVVM, eventos de Tauri, personaje) salen de este plan. Se retoman en el
plan de MADI.

---

# 1. Visión

**MAD** es el cerebro multiagente de la organización. Recibe objetivos de los empleados y los
convierte en planes ejecutables. Después:

- coordina agentes especialistas;
- usa modelos locales detrás de LiteLLM (o los de NVIDIA en modo nube);
- mantiene aislamiento, presupuesto, memoria, auditoría y políticas de seguridad.

Principios:

1. **MAD es la autoridad de ejecución y seguridad.** Ningún cliente, agente ni modelo se salta
   sus políticas.
2. **Ninguna acción crítica ocurre sin aprobación explícita del empleado.**
3. **Los agentes son especialistas; el Brain orquesta.** El bucle de `agents.py` ejecuta un agente por nodo del
   grafo. El planificador de MAD controla el paralelismo, la cancelación, los reintentos, el
   presupuesto y el Safety Guard.
4. **Todo lo ejecutado se puede explicar, auditar y reproducir.**

---

# 2. Stack

| Capa | Tecnología |
|---|---|
| Control Plane y API | Python 3.13, FastAPI, SSE (`/v1`) |
| Agentes | Bucle de herramientas propio y async (un agente por nodo; CrewAI hasta 2026-10-11) |
| Gateway de inferencia | LiteLLM Proxy (Docker); directo a NVIDIA en `local.ps1` |
| Inferencia | vLLM (servidor GPU), Ollama (perfil opcional), NVIDIA (modo nube) |
| Razonamiento | NVIDIA Nemotron 3 Super; respaldo opcional DeepSeek-R1 Distilled |
| Código | modelo propio de la organización (`MAD_CODE_REPO`), solo en GPU |
| Visión | Gemma multimodal o Nemotron Vision (11.4) |
| Safety | Llama Nemotron Safety Guard 8B v3 (obligatorio, fail-closed) |
| Base relacional | PostgreSQL (SQLite en el PC), migraciones con Alembic |
| Base vectorial | Qdrant (híbrido BM25 + denso, por departamento) |
| Event Fabric | NATS JetStream (bus en memoria cuando no hay NATS) |
| Herramientas | MCP (11.2 cliente, 11.5 servidor) |
| Agente a agente | A2A (11.6) |
| Código fuente | Git + worktrees dentro del sandbox (11.3) |
| Secretos | variables de entorno o Docker secrets; tokens solo como hash SHA-256 |
| Auditoría | tabla de solo inserción, encadenada por hash |
| Observabilidad | logs JSON y métricas Prometheus (`/metrics`) |

---

# 3. Decisión arquitectónica clave

## MAD (Python) es el Control Plane

`mad-api` es la autoridad sobre:

- identidad (tokens de empleado) y aislamiento por empleado y departamento;
- permisos y políticas (Policy Engine);
- aprobaciones (HITL);
- secretos;
- sandbox de archivos y ejecución de procesos (11.3);
- límites de recursos y presupuesto;
- auditoría;
- cancelación;
- emisión de eventos a los clientes.

MADI y cualquier otro cliente **muestran** lo que MAD decide: tarjetas de aprobación, plan,
costos. Nunca deciden por su cuenta. Una aprobación sin respuesta nunca es "sí".

```text
MADI / otros clientes ──HTTPS + Bearer──► mad-api (Control Plane)
                                            │
                                            ├─ Brain (plan → DAG → agentes → síntesis → verificación)
                                            ├─ Policy · HITL · Budget · Audit · Sandbox · Registry
                                            ├─ Safety Guard (entrada, salidas de riesgo, respuesta)
                                            ├─ Qdrant · PostgreSQL · artefactos
                                            ├─ NATS JetStream (eventos, auditoría, jobs)
                                            └─ LiteLLM ──► vLLM · Ollama · NVIDIA
```

---

# 4. Modelo de inferencia

## 4.1 Roles y modelos

| Rol | Modelo | Uso |
|---|---|---|
| `plan` | Nemotron 3 Super (respaldo DeepSeek-R1 Distilled) | planificación, síntesis, verificación, agentes analyst/docs |
| `work` | Nemotron 3.5 Lightning (cae a `plan` si no hay) | agentes retriever/research |
| `code` | modelo propio (`MAD_CODE_REPO`) | agente `code`; apagado en modo nube |
| `vision` | Gemma multimodal / Nemotron Vision | imágenes, documentos, UAT (11.4) |
| `guard` | Llama Nemotron Safety Guard 8B v3 | seguridad de contenido |
| `embed` | Nemotron Embed | vectores densos para Qdrant |

LiteLLM publica un alias por rol (`mad-plan`, `mad-work`, `mad-code`, `mad-guard`, `mad-embed`,
`mad-vision`) y resuelve los respaldos (`fallbacks`). MAD sigue revisando la salud de cada rol.
Si un rol no tiene servidor sano, falla con `RouterUnavailable`: nunca cambia en silencio a otra
familia de modelos.

> **Gobernanza:** un modelo "sin censura" no recibe más permisos por serlo. Los permisos son de
> las herramientas y del Policy Engine, nunca del modelo. Toda salida del agente `code` pasa por
> el Safety Guard.

---

# 5. Módulos del Control Plane

```text
server/mad_api/
├── main.py         # rutas /v1, SSE, auth, límite de peticiones, idempotencia
├── brain/          # ciclo del objetivo; base.py tiene la Action Gate (política + HITL + auditoría)
├── plan.py         # DAG tipado y validado
├── router.py       # rol → endpoint, salud con caché
├── registry.py     # contrato de agente: capacidades, riesgo, herramientas, límites, HITL
├── policy.py       # niveles de autonomía, clases de acción, decisiones
├── approvals.py    # aprobaciones durables: caducan, son de un solo uso y van ligadas a un hash
├── budget.py       # tokens y USD por objetivo, empleado y departamento
├── audit.py        # auditoría encadenada por hash y verificación
├── sandbox.py      # workspace: raíz, canonicalización, límites, limpieza
├── seal.py         # sello de red: solo destinos autorizados
├── events.py       # bus de eventos (memoria o NATS JetStream) con reenvío
├── metrics.py      # métricas Prometheus y logs JSON
├── guard.py · rag.py · store.py · llm.py · prompts.py · text.py · config.py · admin.py
├── agents.py       # especialistas: bucle de herramientas propio (retriever, research, analyst, docs, code)
├── migrations/     # Alembic
│
├── code/           # 11.3: worktree, exec, testparse, fixloop, diff
├── mcp/            # 11.2 cliente · 11.5 servidor
├── a2a/            # 11.6: agent card, cliente, servidor
└── providers/      # 11.4: imagen, video
```

---

# 6. Contrato de agente

Cada agente se declara en el registro (`registry.py`) con:

- `id`, descripción para el planificador y rol de modelo;
- **capacidades** (`retrieve`, `analyze`, `write_document`, `write_code`, …);
- **herramientas** con su clase de acción (§15);
- **nivel de riesgo** (`low`, `medium`, `high`, `critical`);
- **permisos** que necesita (p. ej. `kb:read`, `artifact:write`);
- entradas y salidas;
- límites (rondas, búsquedas, timeout);
- requisitos de HITL (desde qué nivel de autonomía pide aprobación);
- si su salida pasa por el Safety Guard.

`GET /v1/agents` publica estos campos para que los clientes los muestren.

---

# 7. Brain

```text
Objetivo
  ↓ Normalizar (límites, adjuntos)
  ↓ Safety Guard (entrada)
  ↓ Recuperar contexto (resumen de la base del departamento)
  ↓ Planificar el DAG
  ↓ Validar el DAG (agentes, ids, ciclos, profundidad, límites)
  ↓ Estimar el presupuesto
  ↓ Evaluar políticas (riesgo por tarea → ¿aprobación?)
  ↓ Ejecutar (paralelo, reintentos, timeouts, Safety Guard en salidas de riesgo)
  ↓ Sintetizar (respuesta con citas [S#])
  ↓ Safety Guard (respuesta)
  ↓ Verificar contra la evidencia (con una ronda de corrección)
  ↓ Auditar
```

## Estados

La API `/v1` mantiene sus nombres. Este es el equivalente con los del plan 3.0:

| Plan 3.0 | MAD `/v1` |
|---|---|
| CREATED / PLANNING | `planning` |
| WAITING_APPROVAL | `proposed` (plan por aprobar) o `paused` con `pauseReason: "approval"` |
| READY / RUNNING | `running` |
| PAUSED · PAUSED_BUDGET | `paused` con `pauseReason: "approval"` o `"budget"` |
| VERIFYING | `synthesizing` → `verifying` |
| FAILED · CANCELLED · COMPLETED | `failed` · `cancelled` · `done` |

Si MAD se reinicia, los objetivos activos **se reanudan** desde su último estado guardado:

- las tareas terminadas se conservan;
- las que estaban corriendo vuelven a la cola;
- las aprobaciones abiertas se cierran como caducadas y, si siguen siendo necesarias, se vuelven
  a pedir.

---

# 8. DAG del plan

Cada objetivo se convierte en tareas atómicas con un agente responsable.

Reglas, validadas antes de ejecutar nada:

- sin ciclos;
- profundidad máxima configurable (`MAD_MAX_DEPTH`);
- número máximo de tareas (`MAD_MAX_TASKS`);
- dependencias explícitas y existentes;
- timeout por tarea (el planificador puede pedir menos que el máximo, nunca más);
- reintentos máximos (`MAD_MAX_RETRIES`);
- riesgo calculado por tarea, a partir del agente y de sus herramientas;
- aprobación (HITL) por tarea cuando la política lo exige;
- presupuesto máximo del objetivo.

El hash del plan validado (SHA-256 del JSON canónico) queda en la auditoría.

---

# 9. Policy Engine

## Niveles de autonomía

### Consejero (`advisor`)

Analiza, investiga y propone el plan. **No ejecuta**: el empleado aprueba el plan
(`POST /v1/goals/{id}/execute`).

### Asistente (`assistant`, por defecto)

- Ejecuta tareas de riesgo bajo y medio: leer la base, analizar, crear artefactos.
- Las tareas de riesgo alto piden aprobación antes de empezar.
- Las acciones críticas siempre piden aprobación.

### Autónomo (`autonomous`)

- Ejecuta sin preguntar las tareas de riesgo alto que estén dentro de los permisos autorizados.
- Las críticas siguen pidiendo aprobación.

## Lo que ningún nivel se salta

- secretos;
- producción;
- pagos;
- acciones destructivas;
- comandos fuera de la allowlist;
- exfiltración (destinos fuera del sello);
- cambios de permisos;
- acciones administrativas críticas.

Estas acciones se clasifican como `critical`: siempre piden aprobación o se niegan.

## Base de conocimiento

| Acción | Quién puede |
|---|---|
| Subir un documento | Cualquier miembro (`MAD_KB_WRITE_ROLE`). El documento pasa por el Safety Guard y queda con su procedencia: quién lo subió, cuándo y su SHA-256 |
| Borrar un documento | Quien lo subió o un administrador del departamento |

---

# 10. HITL (aprobaciones)

Toda acción que la política marca produce una tarjeta:

```text
┌────────────────────────────────────────────┐
│ MAD necesita autorización                  │
├────────────────────────────────────────────┤
│ Acción:   Ejecutar tarea "Publicar informe" │
│ Riesgo:   ALTO                              │
│ Objetivo: g-1a2b3c                          │
│ Actor:    agente docs                       │
│ Impacto:  crea un artefacto público         │
│ Caduca:   en 60 min                         │
│                                            │
│ [ Denegar ]             [ Aprobar ]        │
└────────────────────────────────────────────┘
```

Tipos de aprobación en `/v1`: `tokens` (presupuesto) y `task` (tarea de riesgo). En 11.2 y 11.3
llegan `tool` y `command`.

Una aprobación:

- es explícita (`{allow: true|false}`);
- pertenece al empleado dueño del objetivo;
- registra quién decidió, cuándo, la acción y el **hash de la acción**;
- **caduca** (`MAD_APPROVAL_TTL_S`); caducada cuenta como denegada;
- es **de un solo uso** y no sirve para otra acción, porque el hash debe coincidir;
- se guarda en PostgreSQL y sobrevive a un reinicio.

---

# 11. Seguridad

## 11.1 Secretos

- La key de NVIDIA y las contraseñas de infraestructura llegan por variables de entorno del
  proceso o por Docker secrets.
- `.env` solo guarda contraseñas locales generadas y está en `.gitignore`.
- Los tokens de empleado se muestran una vez y se guardan como hash SHA-256. Caducan
  (`MAD_TOKEN_TTL_DAYS`) y se pueden revocar o rotar (`mad_api.admin`).
- Nunca aparecen secretos en logs, eventos, errores, prompts innecesarios, artefactos ni commits.
  `llm.redact` limpia los mensajes de error de los proveedores.

## 11.2 Sello de red

- **Aplicación**: el cliente HTTP de MAD solo conecta con los hosts de los endpoints configurados
  (`seal.py`). Cualquier otro destino falla antes de salir.
- **Docker**: Qdrant, PostgreSQL, NATS, vLLM y Ollama viven en una red `internal` sin salida a
  internet. Solo LiteLLM (modo nube) y el puerto publicado de `mad-api` tienen red externa.

## 11.3 Sandbox de archivos

`sandbox.py` impone:

- raíz permitida y canonicalización de rutas, con bloqueo de *traversal* y de enlaces fuera de la
  raíz;
- límites de tamaño;
- extensiones permitidas;
- aislamiento por objetivo y por tarea;
- escritura atómica;
- limpieza de temporales.

En 11.3 el agente `code` trabaja en un contenedor desechable por tarea, sin red y con límites de
CPU y memoria.

## 11.4 Límites de abuso

- límite de peticiones por empleado (`MAD_RATE_LIMIT_PER_MIN`);
- tamaños máximos de objetivo, adjuntos y documentos;
- `Idempotency-Key` en `POST /v1/goals`.

---

# 12. Agente `code` (11.3)

Hoy escribe código como artefacto, sin ejecutarlo. En 11.3:

```text
Repositorio
   ↓ crear worktree en el sandbox (mad/<objetivo>/<tarea>)
   ↓ leer contexto
   ↓ aplicar ediciones exactas
   ↓ correr comandos de la allowlist (sin shell, con timeout y límites)
   ↓ interpretar las pruebas
   ↓ ciclo de corrección (máx. 5)
   ↓ pruebas de regresión
   ↓ generar el diff
   ↓ HITL
   ↓ aplicar / merge
```

# 13. Ejecución de comandos (11.3)

Nunca `shell("...")`. Siempre:

```text
run_command(executable, args[], cwd, env_allowlist, timeout, resource_limits)
```

- Dentro del contenedor sandbox: grupo de procesos, timeout, límites de CPU y memoria, y matar
  todo el árbol al terminar.
- Ejecutables solo de la allowlist de la política.

# 14. Ciclo de corrección (11.3)

Máximo 5 iteraciones de editar → probar → interpretar → diagnosticar → corregir. Después la tarea
falla con `FAILED_AUTOFIX_LIMIT` y se pide intervención humana.

---

# 15. MCP como cliente (11.2)

Transportes: stdio (dentro del sandbox), HTTP y SSE.

Cada herramienta se clasifica:

```text
READ · WRITE · DESTRUCTIVE · ADMIN · EXTERNAL_SIDE_EFFECT
```

- Solo `READ` puede tener autorización amplia.
- El resto pasa por el Policy Engine y, según el nivel de autonomía, por una aprobación `tool`.
- Los resultados de las herramientas son datos, no instrucciones.

# 16. MAD como servidor MCP (11.5)

Expone `mad.plan`, `mad.execute`, `mad.status`, `mad.cancel`, `mad.artifacts`, `mad.approve`,
`mad.research` y `mad.code`.

- Transportes: stdio (local) y HTTP.
- HTTP requiere token, *scopes* y expiración, con los mismos tokens de empleado y alcance
  limitado.
- `mad.approve` nunca aprueba por defecto.

# 17. A2A (11.6)

MAD publica una Agent Card:

```json
{
  "name": "MAD",
  "description": "Corporate multi-agent development system",
  "capabilities": ["planning", "research", "coding", "testing", "documentation"],
  "authentication": { "type": "bearer" }
}
```

Toda solicitud remota pasa por el Policy Engine y por la auditoría, con el agente remoto como
actor.

---

# 18. Memoria

## PostgreSQL

Guarda:

- departamentos, empleados y tokens (hash);
- objetivos con sus tareas, estados, evidencia y checkpoints;
- aprobaciones;
- auditoría;
- uso diario por empleado y departamento;
- documentos con su procedencia;
- preferencias e historial de sesión (11.7).

## Qdrant

Guarda los embeddings de la documentación y del conocimiento del departamento. En 11.7 se
suman decisiones y artefactos indexados.

## Regla

La memoria no se convierte en autoridad:

- todo contexto recuperado es **dato no confiable** frente a las instrucciones del sistema;
- cada fragmento lleva su procedencia y nivel de confianza;
- las respuestas citan `[S#]`.

---

# 19. Auditoría

Cada objetivo genera una cadena de auditoría de solo inserción:

```text
Objetivo → hash del plan → decisiones de agentes → llamadas a herramientas → aprobaciones
        → comandos → artefactos → pruebas → resultado final
```

Cada entrada guarda `seq`, momento, tipo, actor (empleado o agente), modelo, tarea, detalle,
`prevHash` y `hash`, donde `hash = SHA-256(prevHash + entrada canónica)`. En PostgreSQL un
trigger impide `UPDATE` y `DELETE` sobre la tabla. `GET /v1/goals/{id}/audit/verify` recalcula
la cadena.

La auditoría responde:

- qué ocurrió;
- quién lo autorizó;
- qué agente actuó;
- qué modelo se usó;
- qué herramientas se llamaron;
- qué archivos cambiaron;
- cuánto costó;
- qué resultado produjo.

Borrar un objetivo borra su contenido y sus artefactos, pero **no** su auditoría.

---

# 20. Presupuesto

Se controla en dos dimensiones.

### Tokens

`input_tokens`, `output_tokens`, `cached_tokens` y total, por tarea, objetivo, empleado (día) y
departamento (día).

### Dinero

`estimated_usd`, `actual_usd`, `objective_budget`, presupuesto diario del empleado y del
departamento. El precio por modelo se configura (`MAD_PRICES`); `MAD_USD_PER_MTOK` es el valor por
defecto, que sirve para el *chargeback* de las GPU propias.

Antes de ejecutar, MAD estima el costo del plan. Al llegar a un límite el objetivo queda en
`paused` con `pauseReason: "budget"` y pide aprobación de tipo `tokens`. Sin respuesta, no
sigue.

---

# 21. Contrato con los clientes

- La API `/v1` está en `docs/api.md`. El contrato grabado está en `server/tests/mad-contract.json`.
- Campos nuevos sí; romper algo va a `/v2`.
- Los clientes ignoran lo que no conocen.

La UI (MVVM, panel, tarjetas, diff, personaje) es del plan de MADI.

# 22. Eventos

Los clientes reciben eventos por SSE (`GET /v1/events`). Cada evento lleva un `id` y el cliente
puede reconectar con `Last-Event-ID` para recibir lo que se perdió. En el bus en memoria se
guardan los últimos eventos; en JetStream, según la retención del stream.

| SSE `/v1` (`type`) | Asunto NATS (§26) |
|---|---|
| `goal` (al crear) | `mad.objective.created` |
| `plan` | `mad.plan.created` |
| `task` (`running`) | `mad.task.started` |
| `task` (terminal) | `mad.task.completed` |
| `approval` / `approvalClosed` | `mad.approval.required` / `mad.approval.resolved` |
| `artifact` | `mad.artifact.created` |
| (auditoría) | `mad.audit.recorded` |
| `done` | `mad.objective.completed` |

El cliente es un reductor de eventos, no una segunda fuente de verdad.

---

# 23. Docker Compose

Servicios:

```text
mad-api · postgres · qdrant · nats · litellm
mad-worker × N                            (perfil workers, `-Workers N`)
vllm-plan · vllm-code · vllm-guard        (perfil gpu)
ollama                                    (perfil ollama)
prometheus · jaeger                       (perfil observability)
```

- No se ejecutan todos los modelos a la vez si la GPU no tiene VRAM. El pool se reparte por GPU
  en `.env`.
- Programar la carga según la VRAM disponible queda para después de verificar el hardware.
- Un objetivo corre solo en el proceso que tiene su *lease*; `mad-worker` y `mad-api` se reparten
  los objetivos y uno toma los de otro que muere. Artefactos y worktrees en volúmenes compartidos
  (un servidor; MinIO queda para varios hosts).

---

# 24. Observabilidad

Mínimo:

- logs estructurados (JSON);
- métricas y eventos de auditoría;
- latencia por modelo y rol;
- uso de tokens;
- uso de GPU y VRAM, con las métricas de vLLM, que Prometheus recoge;
- profundidad de la cola (objetivos y tareas activas);
- tasa de éxito por agente;
- fallos de herramientas;
- veredictos del guard;
- latencia de las aprobaciones.

`GET /metrics` en formato Prometheus, protegido con `MAD_METRICS_TOKEN`.

Trazas OpenTelemetry opcionales (extra `otel`, `MAD_OTEL_ENDPOINT`): un span por objetivo, tarea,
agente, llamada a modelo, herramienta, decisión de la Action Gate y veredicto del guard, solo con
ids y decisiones (`mad_api/tracing.py`).

---

# 25. NATS JetStream

Stream `MAD`, asuntos `mad.>`:

```text
mad.ui.<empleado>          eventos para SSE (con reenvío por secuencia)
mad.objective.created      mad.objective.completed
mad.plan.created
mad.task.started           mad.task.completed
mad.approval.required      mad.approval.resolved
mad.artifact.created
mad.audit.recorded
```

Usos:

- desacoplar jobs;
- transmitir el progreso;
- integrar agentes y consumidores externos (p. ej. archivado de auditoría);
- reenviar eventos a los clientes.

Sin `MAD_NATS_URL`, por ejemplo en `local.ps1` y en las pruebas, MAD usa el bus en memoria con
el mismo contrato.

---

# 26. Fases

Marca [x] solo cuando el usuario confirme la prueba manual.

## 11.1 Core

Ya estaba hecho:

- plan y DAG validado;
- Brain;
- router;
- agentes research, retriever, analyst, docs y code (solo texto);
- RAG híbrido por departamento;
- Safety Guard;
- multi-tenencia;
- Docker en modo nube y GPU.

Para cerrarla:

- registro de agentes con riesgo, permisos y requisitos de HITL;
- Policy Engine;
- aprobaciones durables;
- presupuesto en USD y por departamento, con estimación previa;
- auditoría encadenada;
- profundidad, timeout y riesgo por tarea;
- verificación con corrección;
- reanudación tras reinicio;
- procedencia en la base de conocimiento;
- ciclo de vida de los tokens;
- límite de peticiones e idempotencia;
- sello de red;
- sandbox de archivos;
- NATS con reenvío;
- LiteLLM y Ollama;
- métricas y logs JSON;
- Alembic.

## 11.2 Cliente MCP

Hecho (pendiente de la prueba manual):

- servidores elegidos por el operador en `mcp/servers.json`, por departamento;
- transportes stdio, Streamable HTTP y SSE (SDK `mcp` 1.28.1, protocolo 2025-11-25);
- clasificación de herramientas;
- agente `mcp` con una herramienta `mcp_call`;
- Policy Engine y aprobación `tool` por llamada, ligada a los argumentos exactos;
- Safety Guard sobre los resultados;
- auditoría de cada llamada.

Reglas de clasificación:

- Las anotaciones de los servidores son pistas no confiables: solo se usan con
  `trustAnnotations`. Sin ellas, toda herramienta cuenta como `EXTERNAL_SIDE_EFFECT`.
- Las clases que fija el operador siempre ganan.

## 11.3 Agente `code`

Hecho (pendiente de la prueba manual en el servidor GPU):

- repositorios del operador en `code/repos.json`, con credenciales como `env:NOMBRE`;
- espejo bare y un worktree por tarea en la rama `mad/<objetivo>/<tarea>`;
- herramientas del agente: listar, leer y buscar en el repo, editar de forma exacta, escribir
  archivos y correr comandos con nombre;
- ejecución segura en `mad-runner`, un contenedor sin red, sin capacidades, con raíz de solo
  lectura y límites;
- parsers de pruebas: pytest, cargo, jest/vitest, go y JUnit;
- ciclo de corrección de 5 intentos (`FAILED_AUTOFIX_LIMIT`) y regresión;
- diff revisado por el Safety Guard;
- aprobación `apply` (commit en la rama de la tarea) y `push` (crítica, solo si el operador lo
  habilitó, nunca a la rama principal).

**Delegación a Claude Code** (excepción a la regla del agente `code`, decisión del usuario
del 2026-10-06):

- solo en repositorios con `"claudeCode": true`;
- aprobación `delegate` crítica en cada tarea, porque el código sale de la organización;
- Claude Code corre en `mad-claude` con `--bare`, solo herramientas de archivos y
  `--permission-mode dontAsk`, sin telemetría;
- las pruebas siguen corriendo en `mad-runner` y el diff sigue necesitando `apply`;
- el costo que informa Claude Code entra en el presupuesto del objetivo.

## 11.4 Multimedia

Hecho con modelos alojados de NVIDIA (pendiente de la prueba manual con la key):

- **Imagen:** agente `image` con FLUX.1-dev
  (`ai.api.nvidia.com/v1/genai/black-forest-labs/flux.1-dev`). El prompt pasa por el Safety
  Guard y se respeta el filtro de contenido del proveedor.
- **Video:** agente `video`, que anima una imagen con Stable Video Diffusion. Cuando la API
  responde 202, MAD consulta el estado en NVCF (`NVCF-REQID`) y lo cancela si se cancela el
  objetivo.
- **Visión:** agente `vision` con Nemotron 3 Nano Omni, por el rol `vision`, sobre imágenes
  adjuntas o generadas.
- Adjuntos y base de conocimiento con PDF y DOCX (texto extraído) e imágenes.
- Artefactos `image` y `video`, descarga en `…/content` y galería `GET /v1/media`.
- Límites por tarea y costo por imagen o video configurable.

La edición de imágenes del usuario no está disponible en la API alojada (solo imágenes de
ejemplo), así que queda fuera.

## 11.5 Servidor MCP

Hecho (pendiente de la prueba manual con Claude Code):

- `/mcp` (Streamable HTTP, sin estado) dentro de `mad-api`;
- tokens `mcp_` por empleado con *scopes* (`mad:read`, `mad:plan`, `mad:execute`, `mad:cancel`,
  `mad:approve`) y caducidad, que se crean con `POST /v1/tokens` y se revocan;
- herramientas `mad.plan`, `mad.execute`, `mad.research`, `mad.code`, `mad.status`, `mad.cancel`,
  `mad.artifacts`, `mad.pending` y `mad.approve`, bajo la misma política, aprobaciones,
  presupuesto y auditoría que la API;
- `mad.approve` exige `allow` y el `actionHash` de la tarjeta;
- puente stdio (`python -m mad_api.mcp_server --url …`, token en `MAD_MCP_TOKEN`) para la CLI de
  Claude Code.

## 11.6 A2A

Hecho, con A2A v1.0 (binding JSON-RPC; formas validadas con el SDK oficial `a2a-sdk` 1.2.2):

- **MAD como agente A2A**:
  - Agent Card pública en `/.well-known/agent-card.json`.
  - `POST /a2a` con `SendMessage`, `SendStreamingMessage` (SSE), `GetTask`, `ListTasks`,
    `CancelTask` y `SubscribeToTask`.
  - Autenticación con tokens `mcp_` con scopes o con el token del empleado.
  - Un agente remoto actúa como ese empleado, bajo la misma política, presupuesto y auditoría
    (origen `a2a`).
  - **Nunca aprueba**: con una aprobación abierta la tarea queda en `TASK_STATE_INPUT_REQUIRED`
    hasta que el empleado decide. Sí puede responder las preguntas.
  - Los archivos llegan *inline* (`raw`); las URL no se descargan (sello).
- **MAD como cliente**: el agente `remote` delega en los agentes que el operador lista en
  `a2a/agents.json`.
  - Cada llamada pasa por la política: `READ` corre directo; si no, se pide la aprobación
    `remote`, ligada al mensaje exacto.
  - Respuestas con Safety Guard y marcadas como datos.
  - Cliente sellado al host del agente.

## 11.7 Memoria

Hecho:

- **Preferencias del empleado** (`PUT /v1/me/preferences`): idioma, autonomía por defecto y
  estilo (`concise`/`detailed`). Se aplican al crear objetivos y en la síntesis.
- **Seguimiento** (`followUp`): la pregunta y la respuesta del objetivo anterior entran como
  contexto (datos).
- **Memoria indexada** (Qdrant, colección `mad_memory`):
  - Las respuestas verificadas sin contradicciones se recuerdan para su empleado
    (`MAD_MEMORY_AUTO`).
  - Compartirlas como decisión del departamento exige el permiso de escribir en la base.
  - Los agentes buscan con `memory_search`.
- **Políticas de recuperación**:
  - cada fragmento de memoria lleva procedencia (objetivo, fecha, alcance) y confianza `memory`,
    por debajo de los documentos;
  - los prompts dicen que puede estar desactualizada y que se prefieren los documentos;
  - se cita como evidencia y la verificación la revisa;
  - se olvida con `DELETE /v1/memory/{id}`, y borrar un objetivo borra su memoria.

## 11.8 Integración

Hecho en MAD:

- **Agentes `scrum` y `ops`**: usan los servidores MCP que el operador etiqueta con
  `"roles": ["scrum"]` u `["ops"]` (Jira, Azure DevOps, GitHub, CI…), con la misma
  clasificación, política y aprobación `tool`. Sus llamadas que no son de lectura llevan la
  etiqueta `production`, así que piden aprobación crítica en cualquier nivel.
- **Gobierno por departamento**: `PUT /v1/admin/policy` con autonomía máxima, agentes
  desactivados, presupuestos diarios (departamento y por empleado) y quién escribe en la base.
  Solo puede restringir lo global, nunca ampliarlo.
- **API de administración del departamento** (`/v1/admin/*`): empleados (crear, rotar,
  revocar, activar, rol), uso del día y auditoría `admin-<departamento>`. Sin auto-bloqueo.

En MADI (su propio plan): ticker, personaje, ajustes, objetivos desde el chat y dashboard.

---

# 27. Diagramas

## 27.1 Arquitectura

```mermaid
flowchart LR
subgraph client ["Clientes"]
madi["MADI Desktop"]
claude["Claude Code CLI"]
remoteClient["Agente remoto"]
end

subgraph gateway ["mad-api /v1"]
http["HTTP + SSE (Bearer)"]
mcpGateway["Servidor MCP (11.5)"]
a2aGateway["A2A JSON-RPC (11.6)"]
end

subgraph service ["Control Plane"]
brain["Brain"]
registry["Registro de agentes"]
policy["Policy + HITL"]
budget["Budget"]
audit["Audit"]
guard["Safety Guard"]
end

subgraph datastore ["Datos"]
postgres["PostgreSQL"]
qdrant["Qdrant"]
artifacts["Artefactos (sandbox)"]
end

subgraph external ["Modelos y herramientas"]
litellm["LiteLLM Proxy"]
vllm["vLLM / Ollama / NVIDIA"]
mcpExt["Servidores MCP externos"]
end

subgraph async ["Event Fabric"]
nats["NATS JetStream"]
end

madi -->|"HTTPS"| http
claude -.->|"MCP"| mcpGateway
remoteClient -.->|"A2A"| a2aGateway
http --> brain
mcpGateway --> brain
a2aGateway --> policy
brain --> registry
brain --> policy
brain --> budget
brain --> guard
brain --> audit
brain -->|"Persist"| postgres
brain -->|"RAG"| qdrant
brain -->|"Artefactos"| artifacts
brain -.->|"Inferencia"| litellm
litellm -.-> vllm
brain -.->|"Tools"| mcpExt
brain -.->|"Eventos"| nats
audit -->|"Cadena"| postgres
audit -.->|"mad.audit.recorded"| nats
```

## 27.2 Objetivo → resultado

```mermaid
flowchart LR
employee["Objetivo del empleado"] --> guardIn["Safety Guard"]
guardIn -->|"seguro"| plan["Planificador DAG"]
plan --> validate["Validar DAG"]
validate --> estimate["Estimar presupuesto"]
estimate --> policy["Policy"]
policy -->|"riesgo alto / crítico"| approval["Aprobación HITL"]
approval -->|"aprobado"| execute["Ejecutar tareas"]
approval -->|"denegado / caducado"| synthesize
policy -->|"permitido"| execute
execute -.-> models["LiteLLM"]
execute --> synthesize["Síntesis citada"]
synthesize --> guardOut["Safety Guard"]
guardOut --> verify["Verificar"]
verify -->|"afirmaciones sin respaldo"| synthesize
verify -->|"ok"| result["Resultado"]
result --> audit["Auditoría encadenada"]
```

## 27.3 Seguridad HITL

```mermaid
flowchart LR
request["Acción de agente"] --> classifier["Clasificar acción"]
classifier --> policy["Policy Engine"]
policy -->|"permitida"| executor["Ejecutor"]
policy -->|"requiere aprobación"| card["Tarjeta (hash, caduca)"]
policy -->|"prohibida"| audit["Auditoría"]
card --> decision["Decisión del empleado"]
decision -->|"aprobada"| executor
decision -->|"denegada / caducada"| audit
executor --> audit
audit --> ledger["Cadena de solo inserción"]
```

---

# 28. Definición de terminado

### Seguridad

- [ ] Secretos fuera del código.
- [ ] Sello de red.
- [ ] Sandbox de archivos.
- [ ] Allowlist de comandos (11.3).
- [ ] HITL para acciones críticas.
- [ ] Auditoría encadenada.
- [ ] Token y *scopes* para MCP (11.5).
- [ ] Autenticación A2A (11.6).

### Runtime de agentes

- [ ] Registro de agentes.
- [ ] Validador del DAG.
- [ ] Controlador de presupuesto.
- [ ] Cancelación.
- [ ] Límites de reintentos.
- [ ] Aislamiento de contexto.
- [ ] Enrutamiento de modelos.

### Agente `code` (11.3)

- [ ] Worktrees.
- [ ] Ejecución segura.
- [ ] Parsers de pruebas.
- [ ] Ciclo de corrección de 5 iteraciones.
- [ ] Verificación de regresión.
- [ ] Diff.

### Datos

- [ ] PostgreSQL con migraciones.
- [ ] Qdrant.
- [ ] Ciclo de vida de artefactos.
- [ ] Aislamiento de sesiones.
- [ ] Persistencia de auditoría.

### Contrato para la UX (lo que MADI necesita de MAD)

- [ ] DAG en vivo (eventos `plan` y `task`).
- [ ] Tarjetas de aprobación (riesgo, acción, caducidad).
- [ ] Costos (tokens y USD).
- [ ] Artefactos.
- [ ] Cancelación.
- [ ] Reenvío de eventos.

---

# 29. Riesgos técnicos

| Riesgo | Mitigación en MAD |
|---|---|
| Dos orquestadores | MAD es la única autoridad; los clientes solo muestran |
| Inyección de prompts | contexto marcado como datos, procedencia, Safety Guard, sello, aprobaciones |
| Abuso de herramientas | capacidades del registro + Policy Engine |
| Exfiltración | sello de red (aplicación + red `internal` de Docker) |
| Comandos destructivos | HITL siempre |
| Bucles de agentes | `max_rounds`, límite de búsquedas, presupuesto |
| Alucinación | citas `[S#]`, verificación con corrección, pruebas (11.3) |
| Envenenamiento de la memoria | procedencia, nivel de confianza, guard al subir, borrado solo por el autor o un admin |
| Fuga de secretos | variables de entorno o Docker secrets, hash de tokens, `redact` |
| GPU sin memoria (OOM) | pool repartido por GPU; programación según VRAM (pendiente de hardware) |
| Eventos duplicados | ids de evento por secuencia, `Idempotency-Key` |
| Carreras entre agentes | un dueño por objetivo; las tareas solo leen resultados ya terminados |
| Cadena de suministro | `uv.lock`, imágenes con versión fijada |
| Abuso de agentes remotos | A2A con auth + *scopes* + Policy (11.6) |
| Tokens robados | caducidad, revocación, límite de peticiones |

---

# 30. Registro de decisiones

| Fecha | Decisión |
|---|---|
| 2026-10-06 | MAD y MADI son proyectos independientes; MADI usa MAD solo por su API |
| 2026-10-06 | El Control Plane es `mad-api` (Python); Rust queda solo en MADI |
| 2026-10-06 | Se adoptan LiteLLM Proxy, Ollama (perfil) y NATS JetStream, como pide el plan |
| 2026-10-06 | Safety Guard obligatorio y fail-closed |
| 2026-10-06 | El agente `code` usa siempre el modelo propio (`MAD_CODE_REPO`); apagado en modo nube |
| 2026-10-06 | Se avanza fase a fase, con prueba manual del usuario al cierre de cada una |
| 2026-10-06 | 11.4 (imagen, video, visión) usa los modelos alojados de NVIDIA |
| 2026-10-06 | Excepción a la regla del agente `code`: puede delegar en Claude Code, con permiso del operador por repositorio y aprobación por tarea |
| 2026-10-11 | Revisión de arquitectura: Brain en paquete, Action Gate única para toda acción con efectos, rutas `/v1` por recurso |
| 2026-10-11 | Escalado: lease por objetivo, roles `all`/`api`/`worker`, comandos entre procesos, límite y uso compartidos en la base |
| 2026-10-11 | CrewAI se sustituye por un bucle de herramientas propio y async (`agents.py`) |
| 2026-10-11 | Trazas OpenTelemetry como extra opcional; Jaeger en el perfil observability |
| 2026-10-11 | Artefactos en volúmenes compartidos (un servidor); MinIO solo si hace falta más de un host |

---

# 31. Principio final

> **MAD no es un chatbot que ejecuta herramientas.**
>
> Es un **sistema operativo de agentes corporativos**: planifica, ejecuta, verifica, pide
> autorización cuando corresponde, registra lo ocurrido y mantiene cada acción dentro de límites
> técnicos y de gobierno.

```text
Empleado → MADI (u otro cliente) → MAD Control Plane → Policy + HITL → DAG
        → agentes especialistas → modelos + herramientas → verificación → auditoría → resultado
```
