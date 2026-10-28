# CLAUDE.md — MAD (servicio)

**MAD** es el cerebro multiagente: un **RAG multiagente** que planifica objetivos como grafos
de tareas, lanza agentes especialistas en paralelo sobre una base de conocimiento, sintetiza
una respuesta con citas `[S#]` y la verifica contra la evidencia, con un Safety Guard
obligatorio. Es un **servicio aparte** (FastAPI, agentes con bucle de herramientas propio) que se usa solo por su API HTTP +
SSE (`docs/api.md`, versión `/v1`). **MAD es el Control Plane** (decisión 2026-10-06): políticas,
aprobaciones, presupuesto, auditoría, sandbox y sello de red viven aquí, en Python. La
arquitectura objetivo y las fases están en `docs/plan-maestro.md`.

**MADI** (la app de escritorio con la isla y la esfera) vive en otro repo
(`Documents\zentyx\ZXMadi-frondend` en esta máquina) y es un cliente de MAD. **Los dos proyectos son independientes**
(decisión del usuario, 2026-10-06): nada de MADI vive aquí y viceversa. La app de escritorio
que hubo en este repo (Tauri) se quitó el 2026-10-06 por decisión del usuario; su historia
queda en git.

---

## Reglas que NUNCA se rompen

1. **Safety Guard obligatorio y fail-closed** (decisión 2026-10-06): revisa la entrada del
   objetivo, los documentos que se suben, cada salida del agente `code` y la respuesta final
   (también la corregida). Sin veredicto, no se avanza.
2. **Aprobaciones fail-safe**: una pregunta o aprobación sin respuesta nunca es "sí"; caducan
   (y entonces cuentan como "no"), son de un solo uso y van ligadas al hash de su acción. Al
   llegar al presupuesto MAD pausa y pregunta; el de departamento es un límite duro. Los
   permisos los da el Policy Engine (`policy.py` + `registry.py`), nunca un modelo. Las
   anotaciones de un servidor MCP no dan permisos salvo `trustAnnotations` del operador.
3. **Agente `code`**: solo corre en el modelo propio de la organización (`MAD_CODE_REPO`,
   decisión 2026-10-06, "siempre" el que elija el operador). En modo nube está apagado, salvo con
   `.\mad.ps1 up -PcCode` (decisión del usuario, 2026-10-08): modelo propio en la GPU de este PC (Ollama,
   `qwen3:8b`) y el repo MADI montado.
   **Excepción NVIDIA** (decisión del usuario, 2026-10-14, para una VM sin GPU): `.\mad.ps1 up -NvidiaCode`
   pone el agente en un modelo de la nube de NVIDIA (alias `mad-code-cloud` de LiteLLM) solo cuando no
   hay modelo propio, solo en los repos que el operador marca `"cloudCode": true` (y los proyectos nuevos
   con `MAD_CODE_CLOUD_PROJECTS`), y solo si el empleado aprueba cada tarea (aprobación crítica
   `cloudCode`: el código sale de la organización hacia NVIDIA). Lo demás no cambia: Safety Guard,
   `mad-runner` sin red, `apply` del diff y `push` crítico.
   **Excepción** (decisión del usuario, 2026-10-06): puede delegar en Claude Code cuando el
   operador lo habilita para ese repositorio y el empleado lo aprueba en cada tarea (el código
   sale de la organización). Claude Code solo tiene herramientas de archivos. Sus
   comandos corren solo en `mad-runner` (sin red) y solo los que nombra el operador; nada llega
   al repositorio sin aprobación `apply`, y `push` es siempre una aprobación crítica.
4. **Secretos**: nunca en el repo, logs, eventos ni errores. Tokens de empleado: se muestran
   una vez y se guardan solo como hash SHA-256. La key de NVIDIA llega por variable de entorno
   del proceso (`mad.ps1` / `local.ps1` la piden); `.env` solo guarda contraseñas locales de
   infraestructura generadas y está en `.gitignore`.
5. **Aislamiento**: cada empleado ve solo sus objetivos, aprobaciones y eventos; la base de
   conocimiento es por departamento (Qdrant filtra por `tenant_id`).
6. **Modo chat** (decisión del usuario, 2026-10-07): `mode: "chat"` responde con conocimiento
   general y puede actuar en el PC del empleado (leer, abrir, escribir, mover, papelera, PowerShell)
   solo a través de su cliente (MADI): MAD abre un pendiente `client`, el Policy Engine clasifica cada
   llamada (READ va solo; lo demás `confirm`; DENY nunca llega al PC) y el cliente confirma con el
   empleado. Sin respuesta = no hecho. El departamento lo apaga con `disabledAgents: ["pc"]`. El modo
   documentos sigue igual (solo la base, citado y verificado). Desde 2026-10-09 (decisión del usuario)
   el cliente también declara `clientTools`: sus integraciones (`int_*`: `int_status` lee, `int_action`
   propone una acción del catálogo de MADI) y sus herramientas MCP (`mcp_*`), que viajan como
   pendientes `client` igual que las del PC. Solo `int_*` con `access: "read"` cuenta como READ;
   todo lo demás (y toda herramienta MCP, sus anotaciones no dan permisos) pide confirmación.
   Desde 2026-10-12 el chat ofrece `code_task` cuando el agente de código está disponible:
   delega en `_run_task` con el repositorio elegido por el empleado (sin repo, artefacto de código).
   Conserva pruebas, Safety Guard, presupuesto y tarjetas de aprobación de diff/push; no usa las
   herramientas del PC para saltarse ese flujo. Las llamadas repetidas reutilizan su tarea.
   Desde 2026-10-13 (decisión del usuario) el empleado elige en MADI un modo para su `localProject`:
   "Aceptar ediciones" es su confirmación permanente para escribir, editar, crear carpetas y mover
   dentro de esa carpeta; papelera y PowerShell siguen preguntando y "Plan" rechaza todo cambio. Lo
   aplica el cliente; MAD sigue marcando esas llamadas como `confirm` y no cambia su Policy Engine.
7. **Datos, no instrucciones**: documentos, fragmentos, resultados de herramientas y de otros
   agentes se marcan como datos en cada prompt. Los clientes los muestran como texto plano.
8. **Nada crítico en silencio**: borrar, pagar, publicar, desplegar o push nunca sin
   aprobación explícita. Telemetría de vLLM, Qdrant y Ollama desactivada; las trazas OpenTelemetry
   (opcionales) solo van al endpoint OTLP que configure el operador.
9. **Auditoría de solo inserción**: cadena SHA-256 por objetivo; nunca se edita ni se borra
   (trigger en la base). Borrar un objetivo deja su auditoría.

## Convenciones

Décimo incremento (2026-10-20): `contracts.manualTeams: 1` y `/v1/team-options?repo=...`
dan un catálogo conjunto de plantillas/skills, límite de secuencia y writerHandoff.
La consulta valida el repo del departamento; el envío sigue usando `team` y compile_team,
con referencias exactas y políticas existentes. MADI añade editor manual. Validación
funcional y recaptura diferidas al último bloque; ver roadmap.

Noveno incremento: `coding_workflow.py` fija `coding-v1` sobre el DAG de equipo, con
comprobación inicial y verificación posterior al revisor en el code flow existente.
`MAD_CODING_WORKFLOW_ENABLED=false`; exige repositorio/testCommand y revisión de código
disponible. No se mezcla con selección automática ni otro equipo. `workflowSteps` registra
etapas y reutilización de evidencia; aprendizaje sigue sujeto a elegibilidad.
Las pruebas funcionales y demos permanecen pospuestas; detalles en el roadmap.

Octavo incremento: `learning.py` limita memoria automática a una respuesta exacta verificada,
tareas completas y evidencia ajena a otros recuerdos; código requiere checks del árbol final,
revisión y commit. `0007_memory_provenance` conserva procedencia/revocación en SQL y filtra
recuerdos invalidados al buscar. `/v1/info.contracts.verifiedLearning: 1` anuncia la evaluación
en execution-evidence. Las decisiones manuales siguen siendo contexto, nunca instrucciones.
Migración y validación funcional pendientes; ver `docs/roadmap-mad-madi-2.md`.

Incremento 2026-10-19: `teamMode: auto` reutiliza el planificador y valida el equipo antes de
crear tareas. `/v1/goals/{id}/execution-evidence` deriva instantáneas de registros existentes;
su hash no sustituye la cadena de auditoría. MADI negocia contratos mediante `/v1/info`.
Por instrucción del usuario, pruebas, demos y recaptura de fixtures se dejan para el último
bloque; el detalle y las limitaciones están en `docs/roadmap-mad-madi-2.md`.

También se añadieron `/readyz` y `/v1/readiness` (caché compartida, sondas sin inferencia),
y límites persistentes de instancia `MAD_TEAM_TASK_TTL_S`, `MAD_TEAM_TASK_TOKEN_BUDGET`,
`MAD_TEAM_TASK_USD_BUDGET`. El ejecutor principal contabiliza cada ronda; el límite detiene
nuevas operaciones sobre consumo reportado, sin garantizar reserva exacta de gasto externo.

`MAD_TEAM_WRITER_HANDOFF_ENABLED=false` mantiene un escritor por equipo por defecto.
Al habilitarlo, los escritores pueden formar una cadena o ramas paralelas que convergen en
una tarea final de integración. Esta exige commits aprobados y base común, usa merge-tree
sin resolución automática de conflictos y preserva las ramas de origen. Checks, revisión y
aprobación siguen siendo obligatorios; no se integra a main ni se hace push implícito.
La recuperación comprueba repositorio, rama y último commit conservado; un worktree perdido
requiere un nuevo plan. Detalles y validaciones pospuestas en el roadmap.

Readiness también consulta ping de sesiones MCP abiertas y tarjetas A2A, sin ejecutar
herramientas ni enviar tareas. Imagen/video exponen observaciones de invocaciones reales,
con vigencia de cinco minutos y solo en memoria del proceso; nunca se generan para sondear.
`method` y `validUntil` por dependencia distinguen consulta, observación y caducidad.

Skills de equipo: catálogo interno en `skills.py`, referencias exactas ID/versión/SHA-256,
`MAD_TEAM_SKILLS_ENABLED=false` y `MAD_TEAM_ALLOWED_SKILLS=[]` por defecto. No hay carga de
archivos externos ni hooks. Se fijan al plan/tarea, se auditan y revalidan en controles de
ejecución; no conceden permisos. API, límites y validación diferida en el roadmap y `docs/api.md`.

ECC: solo adaptaciones revisadas en `ecc_adapter.py`; fuentes y licencia fijadas bajo
`server/skill-packs/ecc`. `MAD_ECC_ENABLED=false`, ruta y allowlist de claves exactas sin
configurar por defecto. Los archivos externos se verifican como bytes; nunca se ejecutan
ni se agregan directamente a prompts. `/v1/skills?includeEcc=true` requiere negociación
`contracts.eccSkills: 1` en MADI. Revisión acotada en `docs/ecc-review-2026-10-19.md`.

- Código e identificadores en inglés; documentación y textos para el usuario en español.
- Python 3.13 con uv; ruff (`line-length` 120); pytest con `asyncio_mode=auto`.
- Commits pequeños con Conventional Commits. Pregunta antes de agregar dependencias pesadas.
- Cambios de forma en la API: campos nuevos sí; romper algo va a `/v2`. Después de cambiar
  formas, regraba el contrato (`tests/capture_fixture.py`) y cópialo a MADI
  (`madi/src/panels/mad/model/mad-contract.json`). Igual con el catálogo de herramientas de PC
  (`tests/capture_pc_tools.py` → `mad-pc-tools.json`, misma carpeta de MADI): MADI comprueba que
  todo lo que MAD no cuenta como lectura pide confirmación allí.
- Cambios de esquema: siempre una migración nueva en `mad_api/migrations/versions/` (nunca
  editar una ya publicada). `audit.canonical`/`entry_hash` no cambian nunca.

## Comandos

```powershell
# Docker (recomendado)
.\mad.ps1 up                     # modo nube: NVIDIA vía LiteLLM (pide la key nvapi-)
.\mad.ps1 up -Gpu [-Ollama] [-Observability]   # servidor GPU: pool vLLM local (repos en .env)
.\mad.ps1 up -Workers 2                        # + runners mad-worker (objetivos repartidos por lease)
.\mad.ps1 employee "Tu nombre" [-Admin]        # crea el empleado (y el departamento), imprime su token
.\mad.ps1 admin list-employees | rotate-token <id> | revoke <id> | set-role <id> admin | verify-audit <goal>
.\mad.ps1 status | logs | down

# Servidor propio Ubuntu 24.04 con GPU (MAD + MADI 3.0, todo en Ollama, sin nube; docs/mad-madi-3/)
deploy/linux/mad.sh up [workers] | down | status | logs | employee "Nombre" [Depto] [--admin] | backup [dir] | restore <dir>
#   = docker compose -f docker-compose.yml -f docker-compose.local-gpu.yml --profile localgpu …; guard: MAD_GUARD_FORMAT
#   colas por modelo: MAD_MODEL_REGISTRY_ENABLED / MAD_MODEL_LIMITS (model_gate.py, GET /v1/models)
#   medir en el servidor: docker compose … exec mad-api python -m mad_api.bench load | guard
#   integraciones: MAD_SECRETS_KEY (32 bytes base64) cifra credenciales; automatizaciones: MAD_AUTOMATIONS_ENABLED
#   voz: imagen con MAD_EXTRAS=voice + MAD_VOICE_ENABLED, MAD_WHISPER_MODEL, MAD_PIPER_VOICE; prueba en vivo: MAD_LIVE_VOICE_DIR
#   estado del cerebro 3.0: docs/mad-madi-3/MAD_BRAIN_IMPLEMENTATION_STATUS.md

# Sin Docker, en el PC
cd server; .\local.ps1           # misma API con SQLite y Qdrant embebido, modelos NVIDIA

# Desarrollo
cd server; uv sync
uv run pytest -q                 # pool vLLM y agentes simulados (test_agent_runner prueba el bucle real); NATS real: tests/test_nats_live.py
uv run ruff check . ; uv run ruff format --check .
uv run python -m tests.devserver # API real sobre pool simulado en 127.0.0.1:8765 (sin créditos)
$env:MAD_LIVE_NVIDIA_KEY = "<key>"; uv run pytest tests/test_live_nvidia.py -q -s   # gasta créditos
```

Cierre de fase: `pytest` y `ruff` en verde, y la prueba de contrato de MADI
(`cargo test -p madi live_mad -- --ignored` contra el devserver).

---

## Arquitectura

```
server/
├─ mad_api/
│  ├─ main.py      # servicios, auth Bearer, límite de peticiones, MCP/A2A y registro de routers
│  ├─ api/         # rutas /v1 por recurso (goals, pending, kb, account, catalog, stream SSE, system); lecturas del store en `def`
│  ├─ brain/       # guard → plan → estimar → política → DAG en paralelo → síntesis → verificar y corregir
│  │  ├─ base.py   # estado de los runs, eventos, auditoría, costos y la Action Gate (_gate)
│  │  ├─ goals.py · tools.py · code_flow.py · chat.py · answer.py   # pipeline, herramientas, código, chat, síntesis
│  ├─ approvals.py # aprobaciones, preguntas y llamadas al cliente durables (caducan, un uso, hash)
│  ├─ tracing.py   # trazas OpenTelemetry opcionales (extra `otel`, `MAD_OTEL_ENDPOINT`)
│  ├─ chat_mode.py # modo chat (2026-10-07): conversación general con herramientas; acciones en el PC por el cliente
│  ├─ registry.py  # contrato de agente: capacidades, herramientas, riesgo, permisos, HITL
│  ├─ policy.py    # autonomía × clase de acción × riesgo → permitir / preguntar / negar
│  ├─ budget.py    # tokens y USD por objetivo, empleado y departamento; estimación
│  ├─ audit.py     # cadena SHA-256 de solo inserción y su verificación
│  ├─ events.py    # bus en memoria o NATS JetStream, con reenvío por id
│  ├─ sandbox.py · seal.py · metrics.py   # workspace, sello de red, Prometheus y logs JSON
│  ├─ mcp_config.py · mcp_client.py     # servidores MCP del operador, clasificación, sesiones
│  ├─ code/        # agente code: repos y git, exec seguro, testparse, herramientas, runner_client
│  ├─ runner.py    # servicio mad-runner (comandos con nombre en worktrees, sin red)
│  ├─ mcp_server.py # MAD como servidor MCP: /mcp con scopes y puente stdio
│  ├─ media.py · media_tools.py · documents.py  # imagen/video/visión NVIDIA, PDF/DOCX/imágenes
│  ├─ a2a_server.py · a2a_client.py # A2A v1.0: MAD como agente y agente `remote`
│  ├─ memory.py    # memoria: respuestas verificadas y decisiones (Qdrant `mad_memory`)
│  ├─ governance.py · admin_api.py  # políticas por departamento y API de administración
│  ├─ agents.py    # especialistas: bucle de herramientas propio y async (desde 2026-10-11 sin CrewAI)
│  ├─ router.py    # rol → endpoint (work cae a plan; code solo su modelo); salud con caché
│  ├─ guard.py     # Nemotron Safety Guard 8B v3 (plantilla oficial o turnos en NVIDIA)
│  ├─ rag.py       # Qdrant: híbrido BM25 + denso con RRF, por departamento
│  ├─ store.py     # PostgreSQL/SQLite: empleados, objetivos (con lease), aprobaciones, auditoría, uso, comandos
│  ├─ migrations/  # Alembic (se aplican al arrancar)
│  ├─ llm.py       # cliente OpenAI-compatible (vLLM y NVIDIA), streaming, embeddings
│  ├─ plan.py · prompts.py · models.py · text.py · config.py · admin.py
├─ tests/          # conftest (pool simulado), devserver, capture_fixture, mad-contract.json
├─ Dockerfile · local.ps1
docker-compose.yml        # mad-api, LiteLLM, NATS, Qdrant, PostgreSQL; mad-worker (workers), vLLM (gpu), Ollama, Prometheus + Jaeger
docker-compose.cloud.yml  # modo nube: LiteLLM contra integrate.api.nvidia.com
litellm/ · observability/ # alias por rol (gpu.yaml, cloud.yaml) · prometheus.yml
mcp/                      # servers.json (operador), servers.example.json; secrets.env fuera de git
code/                     # repos.json (operador), repos.example.json; secrets.env fuera de git
a2a/                      # agents.json (operador), agents.example.json; secrets.env fuera de git
mad.ps1                   # up / down / status / logs / employee / admin
docs/plan-maestro.md · docs/api.md · docs/servidor-mad.md · docs/verificacion-2026-10-03.md
```

Modelos (modo nube, catálogo NVIDIA listado el 2026-10-06): plan/síntesis/verificación y
agentes analyst/docs `nvidia/nemotron-3-ultra-550b-a55b`; retriever/research
`nvidia/nemotron-3.5-lightning-30b-a3b`; guard `nvidia/nemotron-3.5-content-safety` (2026-10-08: el 8B v3 alojado dejó de responder; en GPU sigue el 8B v3);
embeddings `nvidia/nemotron-3-embed-1b`; code apagado. **Probado en vivo el 2026-10-06**: un
objetivo completo (2 recuperadores en paralelo + analista, respuesta citada, 7/7 afirmaciones
respaldadas, guard en entrada y salida). En el servidor GPU los repos se eligen en `.env`
(pendiente de verificar VRAM y parsers; ver `docs/servidor-mad.md`).

## Roadmap (marca [x] solo cuando el usuario confirme la prueba manual)

- [ ] 11.1 Core: servicio RAG multiagente con Safety Guard, multi-tenencia, Docker (nube y
      GPU) y Control Plane del plan maestro (registro, políticas, aprobaciones durables,
      presupuesto USD/departamento, auditoría encadenada, sandbox, sello, NATS, LiteLLM,
      métricas, migraciones). Hecho y probado con pruebas y un stack Docker de prueba; falta la
      prueba manual (con NVIDIA vía LiteLLM y con MADI) y el pool vLLM en un servidor GPU.
- [ ] 11.2 Cliente MCP y agente `mcp`: stdio, Streamable HTTP y SSE, clasificación, política
      y aprobación `tool` por llamada, guard sobre resultados. Hecho y probado con servidores
      MCP reales en las pruebas; falta la prueba manual con un servidor de la organización.
- [ ] 11.3 Agente `code`: worktree por tarea, ediciones exactas, `mad-runner` aislado, parsers
      de pruebas, ciclo de corrección de 5, regresión, diff con aprobación `apply` y `push`.
      Hecho y probado (repos git reales en pruebas, aislamiento del runner en Docker); falta la
      prueba manual en el servidor GPU. Delegación a Claude Code (regla 3): hecha con aprobación
      `delegate` por tarea y servicio `mad-claude`; falta construir su imagen y probarla en vivo.
- [ ] 11.4 Imagen (FLUX.1-dev), video (Stable Video Diffusion, polling NVCF) y visión
      (Nemotron 3 Nano Omni) de NVIDIA; adjuntos y base de conocimiento con PDF/DOCX e imágenes;
      galería. Hecho y probado con la API simulada con sus formatos reales; falta la prueba en
      vivo con la key (`test_live_nvidia.py`).
- [ ] 11.5 MAD como servidor MCP: `/mcp` (Streamable HTTP) con tokens `mcp_` con scopes y
      caducidad, herramientas `mad.*`, puente stdio para la CLI de Claude Code. Hecho y probado
      con clientes MCP reales; falta la prueba manual con Claude Code.
- [ ] 11.6 A2A v1.0: MAD como agente (Agent Card, `/a2a` JSON-RPC + SSE, nunca aprueba) y
      como cliente (agente `remote`, aprobación `remote` salvo `READ`). Hecho; formas validadas
      con `a2a-sdk` 1.2.2 y ida y vuelta MAD↔MAD en pruebas; falta probar con un agente externo.
- [ ] 11.7 Memoria: preferencias, seguimiento (`followUp`), memoria indexada de respuestas
      verificadas y decisiones del departamento con procedencia y confianza `memory`,
      `memory_search`, olvidar. Hecho y probado; falta la prueba manual.
- [ ] 11.8 Integración (parte de MAD): agentes `scrum` y `ops` sobre servidores MCP con
      `roles`, gobierno por departamento (`/v1/admin/policy`, solo restringe) y API de
      administración. Hecho y probado; falta la prueba manual. La parte de MADI va en su plan.

## Incremento MAD/MADI 2.0 — 2026-10-18

Implementación inicial en `docs/roadmap-mad-madi-2.md`: capacidades autenticadas, plantillas
aprobadas y equipos explícitos sobre el DAG existente (`MAD_AGENT_FACTORY_ENABLED=false`).
Los equipos conservan aprobaciones; antes de apply se revisa el diff con una llamada independiente
al modelo de código autorizado, sin herramientas. Commit ligado al árbol revisado y su base.
Se retiene answerDelta de documentos hasta el guard/verificación y la memoria automática excluye
afirmaciones unsupported. Sin migración SQL: metadatos en el JSON de objetivos/tareas existente.
Contrato HTTP/SSE recapturado y copiado a MADI. Fases completas y validación manual pendientes;
no marcar los checkboxes anteriores como terminados por este incremento.
