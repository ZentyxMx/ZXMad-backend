# MAD + MADI 3.0 — Fase 0: auditoría de MAD

Fecha: 2026-10-27. Base: `main` en `feeb98f`. Solo lectura del código; cada afirmación remite a un
archivo de `server/mad_api/` (salvo que se indique otra ruta). Nada de este documento se probó en
vivo: es inventario, no validación.

## 1. Inventario técnico

| Área | Qué existe hoy | Dónde |
|---|---|---|
| API | FastAPI `0.2.0`, rutas `/v1` por recurso, SSE, MCP (`/mcp`), A2A (`/a2a`) | `main.py`, `api/*.py`, `admin_api.py`, `mcp_server.py`, `a2a_server.py` |
| Identidad | Departamento → empleado; rol `member`/`admin`; token `mad_…` guardado como SHA-256 con caducidad (90 días); tokens `mcp_` con scopes | `store.py:49-67,157`, `api/deps.py`, `admin_api.py:33-51` |
| Persistencia | PostgreSQL 18 (SQLite en local) con Alembic `0001`–`0009`; el objetivo completo se guarda como JSON en `goals.data` | `store.py`, `migrations/versions/` |
| Ejecución | Plan JSON validado (≤12 tareas, profundidad 6, Kahn) → DAG con ≤4 tareas en paralelo por objetivo, 16 agentes por proceso; leases en `goals` y `mad-worker` | `plan.py`, `brain/goals.py:999-1028`, `store.py:497-558` |
| Estados | Objetivo: planning, proposed, running, paused, synthesizing, verifying, done, failed, cancelled. Tarea: queued, running, waitingApproval, waitingUser, done, failed, cancelled | `models.py:12-16` |
| Recuperación | Al reiniciar, tareas en curso vuelven a `queued`, pendientes caducan y se audita "resumed" | `brain/goals.py:140-158` |
| Agentes | 12 `AgentSpec` fijos en código (retriever, research, analyst, docs, code, image, video, vision, mcp, scrum, ops, remote) + herramientas `pc_*` del modo chat | `registry.py:33-410`, `chat_mode.py:100-189` |
| Plantillas | 14 plantillas v1 (architect, backend, frontend, mobile, database, qa, security, cicd, devops, research, documents, image, code-reviewer, reviewer); no amplían herramientas | `agent_factory.py:50-74` |
| Skills | `SkillManifest` v1 (id, versión, sha256), 3 internas + 2 ECC fijadas; solo texto, nunca dan permisos; ≤3 por tarea | `skills.py`, `ecc_adapter.py` |
| Políticas | autonomía (advisor/assistant/autonomous) × clase de acción × riesgo; etiquetas `NEVER_BYPASS`; política de departamento que solo restringe | `policy.py:47-131`, `governance.py:17-29` |
| Aprobaciones | `pending` (approval/question/client), caducan, un solo uso, ligadas al hash de la acción | `approvals.py`, `store.py:812-826`, `policy.py:97-109` |
| Auditoría | Cadena SHA-256 por alcance, triggers de solo inserción en PG y SQLite | `audit.py`, `migrations/versions/0002_control_plane.py:85-99` |
| Eventos | Bus en memoria o NATS JetStream (stream `MAD`, 7 días); SSE `GET /v1/events` con `Last-Event-ID`, filtro por empleado | `events.py`, `api/stream.py` |
| Modelos | LiteLLM delante de vLLM (GPU), NVIDIA (nube) u Ollama (`qwen3:8b` solo para `code` en el PC); router por rol sin registro en base | `router.py:34-54`, `llm.py`, `litellm/*.yaml` |
| Conocimiento | Qdrant: `mad_chunks` (híbrido BM25 + denso con RRF, por departamento) y `mad_memory` (`emp:`/`dept:`) | `rag.py`, `memory.py` |
| Documentos | Solo lectura: PDF (OCR opcional), DOCX, XLSX, PPTX, CSV, texto, imágenes | `documents.py` |
| Multimedia | Imagen y video por NVIDIA; ComfyUI opcional | `media.py`, `media_comfy.py` |
| Sandbox | `mad-runner` sin red, solo lectura, `cap_drop: ALL`, rlimits; sin `docker.sock` | `docker-compose.yml:260-300`, `code/exec.py` |
| Observabilidad | 19 métricas Prometheus, trazas OTel opcionales sin prompts, logs JSON | `metrics.py:16-55`, `tracing.py` |
| Despliegue | Compose con perfiles gpu/ollama/workers/observability; Caddy solo en `vm.yml`; scripts en PowerShell | `docker-compose*.yml`, `mad.ps1` |
| Pruebas | 39 archivos `test_*.py`, ~310 funciones; contrato HTTP/SSE capturado; aislamiento por departamento | `server/tests/` |

## 2. Matriz de funcionalidades

Leyenda: **E** existente, **P** parcial, **F** faltante.

| Funcionalidad | Estado | Lo que hay | Acción | Riesgo |
|---|---|---|---|---|
| `GET /v1/capabilities`, `/v1/agent-templates`, `POST /v1/goals` | E | Rutas en `api/catalog.py:37,41`, `api/goals.py:29` | Conservar sin cambios de forma | Bajo |
| Organizaciones (multiempresa) | F | Solo departamentos; "organization" no existe | Tabla `organizations` sobre `departments`; migración con organización por defecto | Alto: toca aislamiento |
| Roles, grupos, permisos por herramienta | P | Rol `member`/`admin`, `disabledAgents` por departamento | Grupos y permisos por herramienta en el Policy Engine | Medio |
| OIDC, MFA, sesiones revocables, dispositivos | F | Token Bearer con hash y revocación | OIDC con IdP propio (p. ej. Keycloak); tabla `devices` | Alto |
| Model Router con registro | P | Rol → endpoint, salud con caché 20 s, sin reintentos ni fallback por capacidad | `model_registry` + selección por capacidad, cola por modelo, prioridades | Medio |
| Inferencia local Ollama | P | Ollama solo como `code` en PC (`qwen3:8b`) | Perfil `local-gpu` con Qwen3.5 / Qwen3-Coder / EmbeddingGemma | Medio: VRAM 32 GB |
| Safety Guard local | P | Nemotron Safety Guard 8B en vLLM (GPU) o NVIDIA (nube) | Elegir guard que quepa junto a los demás modelos (ADR-004) | Alto: regla 1, fail-closed |
| Dots (agentes persistentes) | F | Plantillas fijas en código | `dots` + `dot_versions` compilados a plantillas existentes | Medio |
| Personalidades | F | — | Solo presentación; validadas para no tocar permisos | Bajo |
| Planner y DAG | E | Plan validado, dependencias, paralelismo acotado, un reintento | Conservar; añadir checkpoints por paso | Bajo |
| Pausa/reanudación por el usuario | F | `paused` solo interno | `POST /v1/goals/{id}/pause` y `/resume` | Medio |
| Checkpoints e idempotencia de efectos externos | P | JSON completo por ola; `Idempotency-Key` en goals y releases | Tabla `workflow_steps` con clave de idempotencia por efecto | Alto |
| Scheduler, cron, disparadores, webhooks | F | Nada (`grep` sin resultados) | Scheduler en el worker que crea objetivos; nunca proceso permanente | Medio |
| Event Bus y actividad en vivo | E | NATS + SSE con replay | Añadir eventos `dot.*` versionados | Bajo |
| Historial consultable de eventos | P | Eventos en NATS 7 días; logs por tarea en el JSON | Tabla `execution_events` persistente | Medio |
| Aprobaciones | E | Durables, un uso, hash | Reutilizar para Dots, integraciones y envíos | Bajo |
| Notificaciones | F | — | Tabla `notifications` + evento SSE | Bajo |
| Memoria por usuario/departamento/proyecto | E/P | Qdrant `mad_memory`, procedencia, TTL, revocación | Añadir alcance `dot` y `org`; exportación | Medio |
| Conocimiento / RAG | E | Qdrant híbrido por departamento | Conservar; embeddings locales en modo GPU (hoy GPU cae a léxico) | Medio |
| Notas | F | — (MADI tiene grabación y transcripción local de reuniones) | Módulo `notes` con original/editada/resumen/acciones separados | Bajo |
| Documentos generados (DOCX/PDF/XLSX/PPTX) | F | Solo parseo; artefactos md/text/json/imagen/video | Document Engine con versiones (ADR-009) | Medio: dependencias nuevas |
| Jira | F en MAD | MADI crea backlog en Jira desde el PC (`jira.rs`); MAD puede llamar `int_*` del cliente | Conector servidor con OAuth (ADR-007) | Alto: credenciales |
| Correo, Teams, Slack, Calendario, Planner/To Do | F en MAD | MADI tiene Teams por Graph en el cliente | Conectores servidor por capacidad declarada | Alto |
| Voz (VAD/STT/TTS) | F en MAD | MADI transcribe reuniones localmente (whisper) | ADR-008: STT/TTS en MAD o en el cliente | Medio |
| Credenciales de integraciones cifradas | F | Secretos de operador en archivos fuera de git | `integration_credentials` cifradas con clave del servidor | Alto |
| Tool Executor aislado | E | `mad-runner` sin red, sin privilegios | Conservar; extender a herramientas de Dots | Bajo |
| MCP / A2A | E | Cliente y servidor MCP, A2A v1.0 | Conservar; base del MCP Gateway | Bajo |
| Observabilidad de GPU | F | Solo métricas de vLLM | Exportador DCGM o `nvidia-smi` | Bajo |
| Métricas de uso por organización/Dot/modelo | P | Por empleado y departamento | Etiquetas por organización y Dot (sin texto) | Bajo |
| Pruebas de carga | F | — | Suite de carga con pool simulado y con Ollama real | Medio |
| Despliegue Ubuntu (bash, backups, restore) | F | `mad.ps1` (PowerShell), sin `pg_dump` | Scripts bash, respaldo/restauración, rollback | Medio |
| OpenAPI | P | FastAPI lo expone sin auth en `/docs` | Publicar `openapi.json` versionado; cerrar `/docs` en producción | Bajo |

## 3. Mapa de dependencias

```
MADI (Tauri) ──HTTPS/SSE──► Caddy ──► mad-api (FastAPI) ──┬─► PostgreSQL (verdad durable)
                                        │                   ├─► Qdrant (KB y memoria)
                                        │                   ├─► NATS JetStream (eventos)
                                        │                   └─► LiteLLM ─► vLLM | Ollama | NVIDIA
                                        └─ mad-worker (leases en PostgreSQL)
                                             └─► mad-runner (sin red) · servidores MCP · agentes A2A
```

Dependencias críticas para 3.0:
- **Aislamiento**: todo filtra por `owner_id`/`department_id`; una capa de organización debe
  entrar por debajo de esos filtros sin aflojar ninguno.
- **Contrato con MADI**: `tests/mad-contract.json` se copia a `ZXMadi-frondend/src/panels/mad/model/`;
  cualquier forma nueva va como campo opcional o detrás de `contracts.*` en `/v1/info`.
- **Safety Guard**: sin modelo guard disponible, MAD no avanza (regla 1). En el servidor local
  el guard tiene que caber en la GPU junto al resto.

## 4. Análisis de brechas (resumen)

1. **Lo que ya está y conviene conservar**: Control Plane (políticas, aprobaciones, auditoría,
   presupuesto), DAG con leases y recuperación, SSE con replay, sandbox, MCP/A2A, RAG híbrido.
   Esto es la mayor parte del "cerebro" que pide 3.0.
2. **Lo que falta y es estructural**: organizaciones y OIDC; registro de modelos con colas y
   prioridades; Dots persistentes; scheduler/disparadores; checkpoints con idempotencia de
   efectos externos; integraciones del lado del servidor con credenciales cifradas.
3. **Lo que falta y es funcional**: notas, generación de documentos, voz, notificaciones,
   conectores (Jira, Graph, Gmail, Slack, Calendar, Planner).
4. **Lo que choca con el prompt**: el prompt pide pgvector y Redis; MAD ya usa Qdrant y NATS
   con aislamiento y replay probados. Ver ADR-002 y ADR-003.
5. **Hardware**: los documentos actuales no describen el servidor RTX 5090 / 64 GB / Ubuntu
   24.04; el único dimensionamiento (servidor-mad.md:477-479) supone modelos de 8B–120B en vLLM,
   que no caben en 32 GB. Hay que rehacerlo con medidas reales (Fase 1).
