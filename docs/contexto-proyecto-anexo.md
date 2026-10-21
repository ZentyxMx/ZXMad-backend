# MAD: anexo técnico de la revisión

Inventario estático del commit `80b1f5d`, revisado el 18 de octubre de 2026. Complementa el [contexto integral](contexto-proyecto.md). Se extrajo del código sin importar la aplicación, consultar credenciales ni conectarse a servicios.

## Rutas HTTP de la API principal

Los nombres de parámetros son los del código. Las rutas administrativas incorporan el prefijo `/v1/admin`. Este inventario no sustituye los esquemas de `/openapi.json` ni el [contrato explicado](api.md).

| Método | Ruta | Implementación |
|---|---|---|
| `GET` | `/v1/me` | [account.me](../server/mad_api/api/account.py#L25) |
| `GET` | `/v1/me/preferences` | [account.get_preferences](../server/mad_api/api/account.py#L36) |
| `PUT` | `/v1/me/preferences` | [account.put_preferences](../server/mad_api/api/account.py#L40) |
| `GET` | `/v1/memory` | [account.memory_list](../server/mad_api/api/account.py#L44) |
| `POST` | `/v1/goals/{goal_id}/remember` | [account.remember](../server/mad_api/api/account.py#L60) |
| `DELETE` | `/v1/memory/{memory_id}` | [account.forget](../server/mad_api/api/account.py#L68) |
| `GET` | `/v1/tokens` | [account.tokens](../server/mad_api/api/account.py#L76) |
| `POST` | `/v1/tokens` | [account.create_token](../server/mad_api/api/account.py#L95) |
| `DELETE` | `/v1/tokens/{token_id}` | [account.revoke_token](../server/mad_api/api/account.py#L114) |
| `GET` | `/v1/router` | [catalog.router_status](../server/mad_api/api/catalog.py#L27) |
| `GET` | `/v1/chat-models` | [catalog.chat_models](../server/mad_api/api/catalog.py#L31) |
| `GET` | `/v1/agents` | [catalog.agents](../server/mad_api/api/catalog.py#L60) |
| `GET` | `/v1/repos` | [catalog.repos](../server/mad_api/api/catalog.py#L64) |
| `GET` | `/v1/architectures` | [catalog.list_architectures](../server/mad_api/api/catalog.py#L70) |
| `POST` | `/v1/repos/import` | [catalog.import_repo](../server/mad_api/api/catalog.py#L76) |
| `POST` | `/v1/projects` | [catalog.create_project](../server/mad_api/api/catalog.py#L96) |
| `GET` | `/v1/remote-agents` | [catalog.remote_agents](../server/mad_api/api/catalog.py#L136) |
| `GET` | `/v1/mcp` | [catalog.mcp_servers](../server/mad_api/api/catalog.py#L142) |
| `POST` | `/v1/mcp/refresh` | [catalog.mcp_refresh](../server/mad_api/api/catalog.py#L148) |
| `POST` | `/v1/goals` | [goals.submit](../server/mad_api/api/goals.py#L24) |
| `GET` | `/v1/goals` | [goals.goals](../server/mad_api/api/goals.py#L49) |
| `GET` | `/v1/goals/{goal_id}` | [goals.goal](../server/mad_api/api/goals.py#L53) |
| `POST` | `/v1/goals/{goal_id}/execute` | [goals.execute](../server/mad_api/api/goals.py#L61) |
| `POST` | `/v1/goals/{goal_id}/cancel` | [goals.cancel](../server/mad_api/api/goals.py#L66) |
| `DELETE` | `/v1/goals/{goal_id}` | [goals.delete](../server/mad_api/api/goals.py#L71) |
| `POST` | `/v1/goals/{goal_id}/tasks/{task_id}/cancel` | [goals.cancel_task](../server/mad_api/api/goals.py#L76) |
| `POST` | `/v1/goals/{goal_id}/tasks/{task_id}/retry` | [goals.retry_task](../server/mad_api/api/goals.py#L81) |
| `GET` | `/v1/goals/{goal_id}/audit` | [goals.audit](../server/mad_api/api/goals.py#L95) |
| `GET` | `/v1/goals/{goal_id}/audit/verify` | [goals.audit_verify](../server/mad_api/api/goals.py#L100) |
| `GET` | `/v1/goals/{goal_id}/artifacts/{artifact_id}` | [goals.artifact](../server/mad_api/api/goals.py#L105) |
| `GET` | `/v1/goals/{goal_id}/artifacts/{artifact_id}/content` | [goals.artifact_content](../server/mad_api/api/goals.py#L118) |
| `GET` | `/v1/media` | [goals.media_gallery](../server/mad_api/api/goals.py#L127) |
| `GET` | `/v1/kb` | [kb.kb_list](../server/mad_api/api/kb.py#L29) |
| `GET` | `/v1/kb/documents` | [kb.kb_documents](../server/mad_api/api/kb.py#L52) |
| `POST` | `/v1/kb/documents` | [kb.kb_upload](../server/mad_api/api/kb.py#L68) |
| `DELETE` | `/v1/kb/documents/{doc_id}` | [kb.kb_delete](../server/mad_api/api/kb.py#L107) |
| `POST` | `/v1/kb/search` | [kb.kb_search](../server/mad_api/api/kb.py#L120) |
| `GET` | `/v1/kb/audit` | [kb.kb_audit_list](../server/mad_api/api/kb.py#L127) |
| `GET` | `/v1/pending` | [pending.pending](../server/mad_api/api/pending.py#L24) |
| `POST` | `/v1/questions/{qid}/reply` | [pending.reply](../server/mad_api/api/pending.py#L28) |
| `POST` | `/v1/client-calls/{cid}/result` | [pending.client_result](../server/mad_api/api/pending.py#L32) |
| `POST` | `/v1/approvals/{aid}` | [pending.approve](../server/mad_api/api/pending.py#L38) |
| `GET` | `/v1/events` | [stream.events](../server/mad_api/api/stream.py#L21) |
| `GET` | `/healthz` | [system.healthz](../server/mad_api/api/system.py#L19) |
| `GET` | `/metrics` | [system.metrics_route](../server/mad_api/api/system.py#L23) |
| `GET` | `/v1/info` | [system.info](../server/mad_api/api/system.py#L32) |
| `GET` | `/v1/admin/policy` | [admin_api.get_policy](../server/mad_api/admin_api.py#L54) |
| `PUT` | `/v1/admin/policy` | [admin_api.put_policy](../server/mad_api/admin_api.py#L58) |
| `GET` | `/v1/admin/employees` | [admin_api.employees](../server/mad_api/admin_api.py#L69) |
| `POST` | `/v1/admin/employees` | [admin_api.create](../server/mad_api/admin_api.py#L90) |
| `POST` | `/v1/admin/employees/{employee_id}/rotate` | [admin_api.rotate](../server/mad_api/admin_api.py#L99) |
| `POST` | `/v1/admin/employees/{employee_id}/revoke` | [admin_api.revoke](../server/mad_api/admin_api.py#L106) |
| `POST` | `/v1/admin/employees/{employee_id}/activate` | [admin_api.activate](../server/mad_api/admin_api.py#L113) |
| `PUT` | `/v1/admin/employees/{employee_id}/role` | [admin_api.role](../server/mad_api/admin_api.py#L120) |
| `GET` | `/v1/admin/usage` | [admin_api.usage](../server/mad_api/admin_api.py#L127) |
| `GET` | `/v1/admin/audit` | [admin_api.audit](../server/mad_api/admin_api.py#L139) |
| `GET` | `/.well-known/agent-card.json` | [a2a_server.card](../server/mad_api/a2a_server.py#L244) |
| `POST` | `/a2a` | [a2a_server.rpc](../server/mad_api/a2a_server.py#L384) |

Total: **58 combinaciones método/ruta** declaradas con decoradores en estos módulos.

Además se monta `/mcp` con su aplicación de protocolo y FastAPI publica `/docs`, `/redoc` y `/openapi.json`. Los servicios internos `mad-runner` y `mad-claude` tienen sus propias rutas, distintas de esta API de empleados.

## Configuración de la aplicación

Extraída de [config.py](../server/mad_api/config.py). Los valores mostrados son defaults del código, no valores efectivos de un despliegue. Docker, scripts y variables de entorno pueden sobrescribirlos. Las expresiones representan tipos/defaults Python; `None` indica que no hay valor configurado.

Las variables de `Settings` usan `MAD_`; los campos de `Endpoint` se anidan, por ejemplo `MAD_PLAN__URL`. Los precios se configuran mediante `MAD_PRICES`. No se leyeron archivos `.env` ni valores del entorno.

### Settings

| Variable o campo | Tipo | Default declarado |
|---|---|---|
| `MAD_DATABASE_URL` | `str` | `PostgreSQL en postgres:5432/mad; credenciales de ejemplo omitidas` |
| `MAD_QDRANT_URL` | `str` | `'http://qdrant:6333'` |
| `MAD_QDRANT_PATH` | `str &#124; None` | `None` |
| `MAD_QDRANT_API_KEY` | `SecretStr &#124; None` | `None` |
| `MAD_QDRANT_COLLECTION` | `str` | `'mad_chunks'` |
| `MAD_VLLM_API_KEY` | `SecretStr &#124; None` | `None` |
| `MAD_ARTIFACTS_DIR` | `str` | `'/data/artifacts'` |
| `MAD_PLAN` | `Endpoint` | `Endpoint(url='http://vllm-plan:8000/v1', model='mad-plan', thinking_switch=True)` |
| `MAD_WORK` | `Endpoint &#124; None` | `None` |
| `MAD_CODE` | `Endpoint` | `Endpoint(url='http://vllm-code:8000/v1', model='mad-code')` |
| `MAD_CODE_ENABLED` | `bool` | `True` |
| `MAD_CODE_CLOUD` | `Endpoint` | `Endpoint(url='http://litellm:4000/v1', model='mad-code-cloud', api='nvidia')` |
| `MAD_CODE_CLOUD_ENABLED` | `bool` | `False` |
| `MAD_CODE_CLOUD_PROJECTS` | `bool` | `False` |
| `MAD_CODE_CLOUD_PROVIDER` | `str` | `'NVIDIA'` |
| `MAD_VISION` | `Endpoint &#124; None` | `None` |
| `MAD_GUARD` | `Endpoint` | `Endpoint(url='http://vllm-guard:8000/v1', model='mad-guard', max_tokens=100)` |
| `MAD_EMBED` | `Endpoint &#124; None` | `None` |
| `MAD_GUARD_REQUIRED` | `bool` | `True` |
| `MAD_GUARD_TIMEOUT_S` | `float` | `90.0` |
| `MAD_CONCURRENCY` | `int` | `4` |
| `MAD_AGENT_CONCURRENCY` | `int` | `16` |
| `MAD_MAX_TASKS` | `int` | `12` |
| `MAD_MAX_DEPTH` | `int` | `6` |
| `MAD_MAX_ROUNDS` | `int` | `8` |
| `MAD_MAX_RETRIES` | `int` | `1` |
| `MAD_TASK_TIMEOUT_S` | `int` | `600` |
| `MAD_VERIFY_ROUNDS` | `int` | `1` |
| `MAD_RESUME_ON_RESTART` | `bool` | `True` |
| `MAD_ROLE` | `Literal['all', 'api', 'worker']` | `'all'` |
| `MAD_INSTANCE_ID` | `str` | `generado por proceso: host:pid` |
| `MAD_LEASE_S` | `int` | `30` |
| `MAD_SWEEP_S` | `float` | `2.0` |
| `MAD_MAX_GOALS` | `int` | `64` |
| `MAD_GOAL_TOKEN_BUDGET` | `int` | `400000` |
| `MAD_DAILY_TOKEN_BUDGET` | `int` | `4000000` |
| `MAD_DEPARTMENT_DAILY_TOKEN_BUDGET` | `int` | `0` |
| `MAD_GOAL_USD_BUDGET` | `float` | `0.0` |
| `MAD_DAILY_USD_BUDGET` | `float` | `0.0` |
| `MAD_DEPARTMENT_DAILY_USD_BUDGET` | `float` | `0.0` |
| `MAD_PRICES` | `dict[str, Price]` | `generado por proceso: host:pid` |
| `MAD_USD_PER_MTOK` | `float` | `0.0` |
| `MAD_ESTIMATE_TOKENS_PER_TASK` | `int` | `30000` |
| `MAD_ESTIMATE_TOKENS_OVERHEAD` | `int` | `40000` |
| `MAD_APPROVAL_TTL_S` | `int` | `3600` |
| `MAD_TOKEN_TTL_DAYS` | `int` | `90` |
| `MAD_RATE_LIMIT_PER_MIN` | `int` | `240` |
| `MAD_RATE_LIMIT_SHARED` | `bool` | `False` |
| `MAD_KB_WRITE_ROLE` | `Literal['member', 'admin']` | `'member'` |
| `MAD_KB_GUARD` | `bool` | `True` |
| `MAD_NATS_URL` | `str &#124; None` | `None` |
| `MAD_NATS_TOKEN` | `SecretStr &#124; None` | `None` |
| `MAD_NATS_STREAM` | `str` | `'MAD'` |
| `MAD_EVENT_REPLAY` | `int` | `1000` |
| `MAD_SEAL_ENABLED` | `bool` | `True` |
| `MAD_SEAL_EXTRA_HOSTS` | `list[str]` | `generado por proceso: host:pid` |
| `MAD_MCP_CONFIG` | `str &#124; None` | `None` |
| `MAD_MCP_CALL_TIMEOUT_S` | `int` | `60` |
| `MAD_MCP_MAX_CALLS` | `int` | `10` |
| `MAD_MCP_MAX_RESULT_CHARS` | `int` | `20000` |
| `MAD_MCP_GUARD_RESULTS` | `bool` | `True` |
| `MAD_MCP_WORKDIR` | `str` | `'/data/mcp'` |
| `MAD_CODE_REPOS` | `str &#124; None` | `None` |
| `MAD_CODE_WORKDIR` | `str` | `'/work'` |
| `MAD_ADVISORY_DIR` | `Path &#124; None` | `None` |
| `MAD_PROJECTS_ROOT` | `str &#124; None` | `None` |
| `MAD_RUNNER_URL` | `str &#124; None` | `None` |
| `MAD_RUNNER_TOKEN` | `SecretStr &#124; None` | `None` |
| `MAD_CODE_MAX_FIX_ITERATIONS` | `int` | `5` |
| `MAD_CODE_COMMAND_TIMEOUT_S` | `int` | `600` |
| `MAD_CODE_CPU_S` | `int` | `900` |
| `MAD_CODE_MEMORY_MB` | `int` | `4096` |
| `MAD_CODE_MAX_FILE_BYTES` | `int` | `1000000` |
| `MAD_CLAUDE_URL` | `str &#124; None` | `None` |
| `MAD_CLAUDE_TOKEN` | `SecretStr &#124; None` | `None` |
| `MAD_CLAUDE_EXECUTABLE` | `str &#124; None` | `None` |
| `MAD_CLAUDE_MODEL` | `str` | `'sonnet'` |
| `MAD_CLAUDE_MAX_TURNS` | `int` | `40` |
| `MAD_CLAUDE_TIMEOUT_S` | `int` | `1800` |
| `MAD_MEDIA_ENABLED` | `bool` | `False` |
| `MAD_MEDIA_API_KEY` | `SecretStr &#124; None` | `None` |
| `MAD_MEDIA_URL` | `str` | `'https://ai.api.nvidia.com/v1/genai'` |
| `MAD_MEDIA_STATUS_URL` | `str` | `'https://api.nvcf.nvidia.com/v2/nvcf/pexec/status'` |
| `MAD_IMAGE_MODEL` | `str` | `'black-forest-labs/flux.1-dev'` |
| `MAD_VIDEO_MODEL` | `str` | `'stabilityai/stable-video-diffusion'` |
| `MAD_MEDIA_POLL_TIMEOUT_S` | `int` | `600` |
| `MAD_MEDIA_MAX_PER_TASK` | `int` | `4` |
| `MAD_USD_PER_IMAGE` | `float` | `0.0` |
| `MAD_USD_PER_VIDEO` | `float` | `0.0` |
| `MAD_MAX_MEDIA_BYTES` | `int` | `50000000` |
| `MAD_MEMORY_ENABLED` | `bool` | `True` |
| `MAD_MEMORY_AUTO` | `bool` | `True` |
| `MAD_MEMORY_COLLECTION` | `str` | `'mad_memory'` |
| `MAD_A2A_AGENTS` | `str &#124; None` | `None` |
| `MAD_PUBLIC_URL` | `str &#124; None` | `None` |
| `MAD_MAX_ARTIFACT_BYTES` | `int` | `5000000` |
| `MAD_METRICS_TOKEN` | `SecretStr &#124; None` | `None` |
| `MAD_LOG_JSON` | `bool` | `False` |
| `MAD_OTEL_ENDPOINT` | `str &#124; None` | `None` |
| `MAD_CORS_ORIGINS` | `list[str]` | `['tauri://localhost', 'http://tauri.localhost', 'http://localhost:1420']` |

### Endpoint

| Variable o campo | Tipo | Default declarado |
|---|---|---|
| `url` | `str` | `obligatorio` |
| `model` | `str` | `obligatorio` |
| `api` | `Literal['vllm', 'nvidia']` | `'vllm'` |
| `thinking_switch` | `bool` | `False` |
| `max_tokens` | `int` | `8192` |

### Price

| Variable o campo | Tipo | Default declarado |
|---|---|---|
| `input` | `float` | `0.0` |
| `output` | `float` | `0.0` |
| `cached` | `float` | `0.0` |

**99 campos de Settings.** Restricciones numéricas adicionales (`ge`, `le`, `gt`) están en el código fuente; no todos los valores posibles se aceptan.

### Variables del ejemplo de infraestructura

Estas variables pertenecen al Compose/scripts y no todas son campos de Settings. Solo se listan nombres del archivo versionado [.env.example](../.env.example).

```text
VLLM_API_KEY
QDRANT_API_KEY
POSTGRES_PASSWORD
LITELLM_MASTER_KEY
NATS_TOKEN
MAD_METRICS_TOKEN
MAD_RUNNER_TOKEN
MAD_CLAUDE_TOKEN
HF_TOKEN
MAD_HF_OFFLINE
MAD_PLAN_REPO
MAD_PLAN_VLLM_ARGS
MAD_PLAN_THINKING_SWITCH
MAD_PLAN_GPUS
MAD_CODE_REPO
MAD_CODE_TOOL_PARSER
MAD_CODE_GPUS
LITELLM_IMAGE_TAG
NATS_IMAGE_TAG
OLLAMA_IMAGE_TAG
PROMETHEUS_IMAGE_TAG
MAD_API_BIND
MAD_USD_PER_MTOK
```

## Tablas relacionales

Inventario de [store.py](../server/mad_api/store.py). Se muestran los nombres de las columnas; sus tipos, relaciones y restricciones efectivas se consultan en ese archivo y las migraciones. Un campo de identificador no implica por sí solo una clave foránea.

| Tabla | Modelo | Columnas |
|---|---|---|
| `departments` | `Department` | `id`, `name` |
| `employees` | `Employee` | `id`, `department_id`, `name`, `email`, `token_hash`, `role`, `active`, `created_at`, `expires_at`, `last_used_at` |
| `goals` | `GoalRow` | `id`, `owner_id`, `department_id`, `state`, `created_at`, `updated_at`, `data`, `idempotency_key`, `lease_owner`, `lease_until` |
| `audit` | `AuditRow` | `id`, `goal_id`, `employee_id`, `at`, `kind`, `task_id`, `detail`, `seq`, `actor`, `model`, `department_id`, `prev_hash`, `hash` |
| `documents` | `DocumentRow` | `id`, `department_id`, `name`, `chunks`, `uploaded_by`, `updated_at`, `sha256`, `trust` |
| `daily_usage` | `DailyUsage` | `employee_id`, `day`, `tokens`, `usd` |
| `department_usage` | `DepartmentUsage` | `department_id`, `day`, `tokens`, `usd` |
| `pending` | `PendingRow` | `id`, `goal_id`, `owner_id`, `task_id`, `kind`, `action_hash`, `view`, `status`, `created_at`, `expires_at`, `decided_at`, `decided_by`, `answer` |
| `api_tokens` | `ApiToken` | `id`, `employee_id`, `name`, `token_hash`, `scopes`, `created_at`, `expires_at`, `last_used_at`, `revoked` |
| `preferences` | `Preferences` | `employee_id`, `data`, `updated_at` |
| `memories` | `MemoryRow` | `id`, `goal_id`, `employee_id`, `department_id`, `scope`, `title`, `chunks`, `created_at` |
| `department_policies` | `DepartmentPolicyRow` | `department_id`, `data`, `updated_at`, `updated_by` |
| `goal_commands` | `GoalCommandRow` | `id`, `goal_id`, `kind`, `task_id`, `by`, `created_at`, `done_at` |
| `rate_hits` | `RateHit` | `key`, `window`, `count` |

Las tareas, evidencias, verificación y metadatos de artefactos viven dentro del JSON de `goals.data`. Los archivos de artefactos están en disco; los fragmentos y vectores en Qdrant.

### Migraciones

| Revisión | Archivo |
|---|---|
| `0001` | [0001_initial.py](../server/mad_api/migrations/versions/0001_initial.py) |
| `0002` | [0002_control_plane.py](../server/mad_api/migrations/versions/0002_control_plane.py) |
| `0003` | [0003_api_tokens.py](../server/mad_api/migrations/versions/0003_api_tokens.py) |
| `0004` | [0004_memory.py](../server/mad_api/migrations/versions/0004_memory.py) |
| `0005` | [0005_department_policies.py](../server/mad_api/migrations/versions/0005_department_policies.py) |
| `0006` | [0006_scale_out.py](../server/mad_api/migrations/versions/0006_scale_out.py) |

## Inventario de pruebas

Se cuentan definiciones `test_*` por análisis de sintaxis. No se ejecutaron pruebas para generar este inventario; parametrización y marcas de omisión hacen que el total ejecutado pueda ser distinto.

| Módulo | Funciones test declaradas |
|---|---|
| [test_a2a.py](../server/tests/test_a2a.py) | 5 |
| [test_agent_runner.py](../server/tests/test_agent_runner.py) | 6 |
| [test_api.py](../server/tests/test_api.py) | 9 |
| [test_brain.py](../server/tests/test_brain.py) | 10 |
| [test_chat_execution.py](../server/tests/test_chat_execution.py) | 8 |
| [test_chat_mode.py](../server/tests/test_chat_mode.py) | 28 |
| [test_citations.py](../server/tests/test_citations.py) | 4 |
| [test_code_agent.py](../server/tests/test_code_agent.py) | 22 |
| [test_control_plane.py](../server/tests/test_control_plane.py) | 20 |
| [test_governance.py](../server/tests/test_governance.py) | 4 |
| [test_live_nvidia.py](../server/tests/test_live_nvidia.py) | 5 |
| [test_llm_guard_router.py](../server/tests/test_llm_guard_router.py) | 9 |
| [test_mcp.py](../server/tests/test_mcp.py) | 12 |
| [test_mcp_server.py](../server/tests/test_mcp_server.py) | 2 |
| [test_media.py](../server/tests/test_media.py) | 8 |
| [test_memory.py](../server/tests/test_memory.py) | 5 |
| [test_nats_live.py](../server/tests/test_nats_live.py) | 1 |
| [test_projects.py](../server/tests/test_projects.py) | 7 |
| [test_rag.py](../server/tests/test_rag.py) | 3 |
| [test_repo_imports.py](../server/tests/test_repo_imports.py) | 4 |
| [test_scale_out.py](../server/tests/test_scale_out.py) | 6 |
| [test_store.py](../server/tests/test_store.py) | 7 |
| [test_text_plan.py](../server/tests/test_text_plan.py) | 6 |
| [test_tracing.py](../server/tests/test_tracing.py) | 2 |

Total estático: **193 funciones**.

### Utilidades de integración

| Archivo | Propósito |
|---|---|
| [conftest.py](../server/tests/conftest.py) | Fixtures y servicios/modelos simulados. |
| [devserver.py](../server/tests/devserver.py) | API real con pool simulado para desarrollo e integración con MADI. |
| [capture_fixture.py](../server/tests/capture_fixture.py) | Captura el contrato HTTP/SSE. |
| [capture_pc_tools.py](../server/tests/capture_pc_tools.py) | Captura el catálogo de herramientas del PC. |
| [capture_repo_import.py](../server/tests/capture_repo_import.py) | Captura del contrato de importación de repositorios. |
| [mcp_test_server.py](../server/tests/mcp_test_server.py) | Servidor MCP de prueba. |
| [fake_claude.py](../server/tests/fake_claude.py) | Simulador de Claude para pruebas. |
| [a2a_interop.py](../server/tests/a2a_interop.py) | Comprobación de formas de protocolo con SDK A2A. |
| [mad-contract.json](../server/tests/mad-contract.json) | Fixture del contrato con el cliente. |
| [mad-pc-tools.json](../server/tests/mad-pc-tools.json) | Fixture de clasificación y catálogo de PC. |
