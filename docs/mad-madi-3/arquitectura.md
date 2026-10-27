# MAD + MADI 3.0 — Arquitectura objetivo, contratos y modelo de datos

Propuesta. Se apoya en lo existente (ver `auditoria.md`) y en las decisiones de `adr.md`. Nada de
lo descrito aquí como "nuevo" está implementado.

## 1. Arquitectura objetivo

```
                        MADI (Windows / macOS): widget, ventana, voz local, acciones locales
                                   │  HTTPS + SSE (contrato /v1, negociado en /v1/info)
                                   ▼
                              Caddy (TLS)
                                   │
          ┌──────────────── mad-api (FastAPI, monolito modular) ────────────────┐
          │ identity/tenancy · dots · skills · workflows (DAG existente)        │
          │ approvals · notes · documents · integrations · notifications        │
          │ model registry/router · memory · kb · audit · admin                 │
          └───────┬──────────────┬──────────────┬──────────────┬────────────────┘
                  │              │              │              │
             PostgreSQL       Qdrant      NATS JetStream     LiteLLM ──► Ollama (RTX 5090)
          (verdad durable) (KB, memoria)  (eventos, replay)              qwen3.5:9b / 4b
                  ▲                                                     qwen3-coder:30b (bajo demanda)
                  │ leases                                              embeddinggemma
          mad-worker ×N: ejecuta objetivos, scheduler, conectores
                  │
          mad-runner (sin red) · conectores (egress controlado) · MCP · A2A
```

Principios:
- MADI nunca habla con modelos ni con integraciones de la organización directamente para trabajo
  de Dots: todo pasa por MAD (políticas, aprobaciones, auditoría).
- Un Dot o una automatización programada no consumen GPU mientras esperan: el scheduler crea un
  objetivo a su hora y el worker lo ejecuta con la cola del Model Router.
- Las instrucciones del modelo nunca sustituyen al Policy Engine.

## 2. Model Router

Se extiende `router.py` sin cambiar los alias por rol:

| Pieza | Hoy | 3.0 |
|---|---|---|
| Registro | `config.py` + YAML de LiteLLM | Tabla `model_registry` (alias, proveedor, etiqueta, capacidades, contexto, concurrencia, prioridad, residencia) sembrada desde config |
| Selección | rol fijo | rol + capacidades requeridas (`tools`, `json`, `vision`, `code`, `es`) + límite de contexto |
| Fallback | ninguno entre familias | solo a un modelo con las mismas capacidades requeridas; si no hay, error explícito |
| Concurrencia | semáforo global de 16 agentes | semáforo por modelo + 3 clases de prioridad (interactivo, Dot, programado) con cola acotada y rechazo (backpressure) |
| Reintentos | LiteLLM `num_retries` | reintento con backoff solo en errores transitorios; nunca reintenta efectos externos |
| Uso | por empleado y departamento | + `model_usage` por organización, Dot y modelo (sin texto) |

## 3. Estados

Se conservan los estados actuales del contrato `/v1` (MADI ya los muestra). Correspondencia con
los del prompt 3.0:

| Prompt 3.0 | MAD hoy | Cambio |
|---|---|---|
| created | (implícito al crear) | ninguno |
| scheduled | — | nuevo estado de objetivo para ejecuciones programadas |
| queued | tarea `queued`; objetivo sin lease | ninguno |
| planning | `planning` | ninguno |
| running | `running`, `synthesizing`, `verifying` | ninguno |
| waiting_tool | tarea `waitingUser` (llamada al cliente) | se distingue `waitingTool` como estado nuevo de tarea |
| waiting_approval | tarea `waitingApproval` | ninguno |
| paused | `paused` (solo interno) | pausa/reanudación por el usuario |
| completed | `done` | ninguno (no se renombra) |
| failed / cancelled | igual | ninguno |

Estados nuevos van detrás de `contracts.workflowStates: 1`; un MADI antiguo los ve como su estado
más cercano.

## 4. Contratos API propuestos (todos nuevos, versión `/v1`, campos camelCase)

Convenciones: Bearer de empleado; `Idempotency-Key` obligatorio en todo POST que cree algo o
cause un efecto externo; paginación por cursor (`?cursor=&limit=`, respuesta `nextCursor`) en las
listas nuevas; errores `{ "error": { "code", "message" } }` como hoy.

| Recurso | Rutas |
|---|---|
| Dots | `GET/POST /v1/dots`, `GET/PATCH/DELETE /v1/dots/{id}`, `GET /v1/dots/{id}/versions`, `POST /v1/dots/{id}/test`, `POST /v1/dots/{id}/activate`, `POST /v1/dots/{id}/pause`, `GET /v1/dot-templates` |
| Ejecuciones | `POST /v1/goals/{id}/pause`, `POST /v1/goals/{id}/resume`, `GET /v1/goals/{id}/events?cursor=` (historial persistido) |
| Programación | `GET/POST /v1/schedules`, `PATCH/DELETE /v1/schedules/{id}` |
| Notas | `GET/POST /v1/notes`, `GET/PATCH/DELETE /v1/notes/{id}`, `POST /v1/notes/{id}/summarize`, `POST /v1/notes/{id}/extract-tasks` |
| Documentos | `GET/POST /v1/documents`, `GET /v1/documents/{id}/versions`, `GET /v1/documents/{id}/versions/{v}/content`, `POST /v1/documents/{id}/export?format=` |
| Integraciones | `GET /v1/integrations`, `POST /v1/integrations/{provider}/connect` (OAuth), `DELETE /v1/integrations/{id}`, `GET /v1/integrations/{id}/capabilities` |
| Notificaciones | `GET /v1/notifications`, `POST /v1/notifications/{id}/read` |
| Modelos | `GET /v1/models` (registro visible), `GET /v1/admin/models`, `PUT /v1/admin/models/{alias}` |
| Organizaciones | `GET /v1/admin/organization`, `GET/POST /v1/admin/departments` |
| Voz (si ADR-008 B) | `POST /v1/voice/transcribe`, `POST /v1/voice/speak` |

Se anuncian en `/v1/info.contracts` (`dots`, `schedules`, `notes`, `documents`, `integrations`,
`notifications`, `modelRegistry`, `workflowStates`). OpenAPI se genera de FastAPI y se versiona
como `docs/openapi-v1.json` en cada fase.

### Eventos de actividad (SSE, nuevos tipos)

`dot` (estado de un Dot: `id`, `status`, `goalId`, `taskId`, `tool`, `startedAt`), `notification`,
`schedule`, `note`, `document`. Todos llevan `v: 1`. Los tipos existentes no cambian. El historial
se persiste en `execution_events` para consultarlo después (hoy solo vive 7 días en NATS).

## 5. Modelo de datos

Tablas existentes que se **reutilizan** (no se duplican): `departments`, `employees` (= users),
`goals` (= workflow_runs), `pending` (= approvals), `audit` (= audit_events), `memories`,
`documents` (documentos de la base de conocimiento), `daily_usage`/`department_usage`,
`department_policies`, `api_tokens`.

Tablas **nuevas** (una migración por fase, nunca editar las publicadas):

| Tabla | Columnas clave | Aislamiento |
|---|---|---|
| `organizations` | id, name, created_at | raíz |
| `departments.organization_id` | FK NOT NULL (organización por defecto en la migración) | — |
| `devices` | id, employee_id, platform, name, last_seen_at, revoked | por empleado |
| `model_registry` | alias PK, provider, tag, capabilities JSON, context, concurrency, priority, residency, enabled | global (admin) |
| `model_usage` | day, organization_id, department_id, employee_id, dot_id, alias, tokens, requests, errors | por organización |
| `dots` | id, organization_id, owner_id, department_id, name, avatar, status, current_version, shared | org + dueño |
| `dot_versions` | dot_id, version, manifest JSON (validado), manifest_sha256, created_by | vía `dots` |
| `schedules` | id, owner_id, dot_id, cron, timezone, next_run_at, enabled, last_goal_id | por dueño |
| `workflow_steps` | goal_id, task_id, attempt, effect_key UNIQUE, status, external_ref, checked_at | vía `goals` |
| `execution_events` | id, goal_id, owner_id, type, payload JSON (sin secretos), at | por dueño |
| `notes` | id, owner_id, organization_id, title, original_text, edited_text, summary, suggested_actions JSON, tags, project | por dueño |
| `generated_documents` | id, owner_id, organization_id, title, kind, current_version | por dueño |
| `document_versions` | document_id, version, format, sha256, path, created_by_goal | vía documento |
| `integrations` | id, organization_id, employee_id, provider, scopes, status | org + empleado |
| `integration_credentials` | integration_id, ciphertext, nonce, key_id, expires_at | nunca sale del servidor |
| `notifications` | id, employee_id, kind, title, body, ref, read_at | por empleado |

Notas:
- `skills`/`dot_skills`/`tools`/`permissions` del prompt no se crean como tablas: skills y
  herramientas son catálogos versionados y fijados por sha256 en código (`skills.py`,
  `registry.py`); los permisos los decide `policy.py`. Si el catálogo de skills crece con skills
  de la organización, se añade `skills` en su fase.
- `generated_documents` se llama así para no chocar con `documents` (base de conocimiento).
- Todas las consultas nuevas filtran por organización y dueño; cada tabla nueva tiene prueba de
  acceso cruzado.
