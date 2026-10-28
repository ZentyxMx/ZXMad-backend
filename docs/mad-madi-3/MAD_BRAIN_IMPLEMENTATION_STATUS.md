# MAD 3.0 Brain — estado de implementación

Fuente de verdad del avance del cerebro de MAD 3.0 (prompt "Implementación real — MAD 3.0 AI Brain").
Estados: **FUNCIONAL** (probado con pruebas automáticas y con modelo real), **IMPLEMENTADO** (pruebas
automáticas, sin prueba con modelo real), **PARCIAL**, **PENDIENTE**. Nada se marca funcional sin
evidencia. Última actualización: 2026-10-28 (bloques A, D, E y F).

## Decisión de arquitectura del Bloque A

El cerebro se construye **sobre el motor de objetivos existente** (no un segundo motor): una ejecución
de `/v1/brain/execute` es un objetivo, así hereda Safety Guard, Policy Engine, Action Gate con
aprobaciones ligadas al hash, presupuesto, auditoría encadenada, leases entre workers, recuperación tras
reinicio y eventos SSE con reenvío. Lo nuevo decide **qué ruta y qué modelo** y añade **herramientas del
servidor**.

## Bloque A — Núcleo ejecutable

| Módulo | Estado | Archivos | Pruebas | Resultado | Pendientes |
|---|---|---|---|---|---|
| Cliente Ollama / inventario | FUNCIONAL | `server/mad_api/ollama.py`, `MAD_OLLAMA_URL` | `test_ollama_inventory_reports_what_is_installed_and_loaded` | Contra Ollama 0.40.6 real: etiquetas, capacidades (`tools`, `thinking`, `embedding`…), VRAM cargada | Las llamadas de inferencia siguen por la API OpenAI (LiteLLM u Ollama `/v1`), no por la nativa |
| Model Router (colas, prioridades, capacidades) | FUNCIONAL | `model_gate.py`, `router.py`, `llm.py` | `tests/test_model_gate.py` (13) | Activo en la demo real: cola por modelo, `/v1/models` | Tabla editable `model_registry`, `model_usage` por organización/Dot, backoff |
| Selección de nivel de modelo | FUNCIONAL | `api/brain.py` (`route`) | `test_brain_execute_answers_a_simple_question_on_the_light_model` | Consulta simple → `work` (ligero); operaciones → `plan` (general); conocimiento → pipeline de documentos | Código → `code` cuando haya modelo de código local configurado |
| Control de razonamiento en Ollama | FUNCIONAL | `config.py` (`thinking_param`), `llm.py` | `test_reasoning_effort_dialect_turns_thinking_off` | Medido: "ok" pasa de 203 a 2 tokens de salida con `reasoning_effort: "none"` | Verificar que LiteLLM lo reenvía a Ollama en el perfil `localgpu` |
| Intent Engine | FUNCIONAL | `intent.py` | `test_rules_place_obvious_requests`, `test_model_classification_is_validated_and_falls_back` | Reglas ES/EN; modelo solo si las reglas no deciden, salida validada con Pydantic; si falla, respuesta general sin herramientas | Afinar reglas con peticiones reales; categorías sin Dots ejecutores aún |
| Brain Orchestrator (API) | FUNCIONAL | `api/brain.py`, `api/stream.py` | 4 pruebas HTTP en `tests/test_brain_api.py` | `POST /v1/brain/execute` (202), `GET /v1/brain/runs/{id}`, `/events` (SSE con cursor), `/cancel`; identidad solo del token (campos extra → 422); ejecuciones ajenas → 404 | `selectedDots` vacío hasta el Bloque B |
| Tool Registry / Executor | FUNCIONAL | `server_tools.py`, `brain/chat.py` (`_chat_server_tool`) | `test_a_note_tool_call…`, `test_invalid_unavailable_and_advisor_denied…`, `test_calculator…`, `test_tool_arguments…` | Validación Pydantic → Policy Engine/Action Gate → ejecución con límite de tiempo → auditoría; errores tipados | Herramientas de integración reales (Bloque E) |
| Herramientas `current_datetime`, `calculator` | FUNCIONAL | `server_tools.py` | ídem | Real: 1200×1,16+45 = 1437 y día de la semana correctos | — |
| Notas y tareas (`notes_*`, `tasks_*`) | FUNCIONAL | `store.py` (`NoteRow`, `TodoRow`), migración `0010_notes_todos` | ídem + `tests/test_store.py` (migraciones = modelos) | Real: nota persistida, solo visible para su dueña | API REST propia de notas/tareas (`/v1/notes`) para MADI |
| Integraciones no configuradas | FUNCIONAL | `server_tools.py` (`jira_*`, `email_*`, `calendar_list`) | ídem | `capability_unavailable` tipado; nunca resultados inventados; `GET /v1/tools` las lista con `available: false` | Conectores reales |
| Recibos de herramientas del servidor | FUNCIONAL | `chat_execution.py` (`server_actions`) | `test_server_actions_appear…` | El resumen y el revisor usan las filas guardadas, no el texto del modelo | — |
| Revisión de ejecución con modelos pequeños | FUNCIONAL | `chat_mode.py` (`needs_execution_review`) | `test_execution_review_is_skipped_only…` | Hallazgo real: el revisor de 4B rechazaba respuestas de conocimiento general. Ahora solo se revisa si se pidió, intentó o afirmó una acción | — |

### Suite automática

`pytest` completo tras los bloques A, D, E y F: 439 correctas, 8 omitidas (NVIDIA, NATS y voz en vivo sin sus variables;
la de voz se corrió aparte con los modelos reales y pasó); `ruff check` y `ruff format --check` limpios.
`tests/test_code_agent.py` falló una vez de forma intermitente bajo carga (descargas y otras suites en paralelo); en
una máquina tranquila pasa completo igual que la línea base sin cambios (49/49 ambos).

### Evidencia con modelo real (2026-10-28)

Entorno: este PC (RTX 5060 Laptop 8 GB, no la 5090), Ollama 0.40.6, MAD con SQLite y Qdrant embebido.
Modelos: `qwen3.5:4b-q4_K_M` (plan y ligero), `llama-guard3:1b` (guard, `MAD_GUARD_FORMAT=llama-guard`),
`embeddinggemma:300m` (embeddings). Peticiones HTTP reales a `/v1/brain/execute`.

| Prueba del prompt | Resultado | Tiempo | Detalle |
|---|---|---|---|
| 1. Consulta simple ("¿Qué es una API REST?") | OK | 14,2 s | `general_question` por reglas, modelo ligero, sin herramientas ni Dots; guard en entrada y salida |
| 2. Dot individual ("Astra, crea una nota…") | OK (Dot sugerido, no ejecutor) | 14,1 s | `notes_create` real, nota en `notes`, auditoría `mad.notes_create: ok`, revisión de ejecución `ok` con el recibo |
| 7. Aislamiento (otro departamento busca la nota) | OK | 12,1 s | `notes_search` y `kb_search` sin resultados para la otra empleada |
| 8. Inferencia real con herramientas | OK | 21,4 s | `calculator` + `current_datetime` reales; métricas `mad_model_seconds`, `mad_tool_calls_total`, `mad_guard_verdicts_total` |

Primera corrida de las pruebas 1 y 2: **fallaron** (respuesta de respaldo "No pude verificar…"). Causas
encontradas y corregidas: Qwen3.5 razonaba por defecto (el revisor agotaba 1200 tokens) y los recibos no
incluían las herramientas del servidor. Las cifras de arriba son de la corrida posterior a las correcciones.

## Bloque D — Capacidades empresariales (2026-10-28)

| Módulo | Estado | Archivos | Pruebas | Resultado | Pendientes |
|---|---|---|---|---|---|
| Notes Engine | FUNCIONAL | `api/workspace.py`, `NoteRow.original` (migración `0011`) | `tests/test_workspace.py` | `GET/POST /v1/notes`, `PATCH`, `DELETE`; el texto original nunca se reescribe (`original` + `edited`); privado por empleado | Resumen y extracción de tareas con IA (hoy lo hace el chat con las herramientas) |
| Tasks Engine | FUNCIONAL | `api/workspace.py`, `TodoRow` | ídem | `GET/POST /v1/tasks`, `PATCH` (estado, fecha, prioridad), `DELETE`; abiertas primero por vencimiento | Sincronía con Planner / To Do (Bloque E) |
| Document Engine | FUNCIONAL | `document_engine.py`, `GeneratedDocumentRow`, `DocumentVersionRow` | 7 formatos + archivo roto + versiones + privacidad + herramienta del chat | DOCX, XLSX, PPTX, PDF (escritor propio, Helvetica WinAnsi, varias páginas), MD, CSV, TXT; cada archivo se reabre con un lector independiente antes de guardarse; versiones con sha256; descarga verificada contra el hash | Conversión de alta fidelidad con LibreOffice en contenedor (autorizada, sin hacer); plantillas corporativas |
| Herramienta `documents_generate` | FUNCIONAL | `server_tools.py`, `chat_execution.py` | `test_the_chat_generates_a_real_document_with_a_receipt` | El modelo da contenido estructurado, el motor crea el archivo; recibo durable "Documento generado: … (XLSX, v1) · url" | Probarla con el modelo real |
| Automation Engine | FUNCIONAL (simulado) | `automations.py`, `cron.py`, `AutomationRow`, `AutomationRunRow` | `test_cron_next_runs`, `test_automations_run_once…`, `test_webhooks…`, `test_automation_definitions…` | Cron de 5 campos con zona horaria, intervalos, manual y webhook (secreto propio, solo hash); cada ejecución es un objetivo del dueño con prioridad `scheduled`; reclamo atómico + clave de idempotencia (nunca dos veces); historial | Disparo por eventos internos; notificaciones dedicadas (hoy: eventos SSE del objetivo); probar el planificador con el modelo real |
| Knowledge Engine | EXISTENTE | `rag.py`, `documents.py`, `/v1/kb/*` | suite previa | Ya cumplía: PDF/DOCX/TXT/MD/CSV/XLSX/PPTX, híbrido con citas y "sin evidencia" | Alias `/v1/knowledge/search` no añadido (usar `/v1/kb/search`) |
| Memory Engine | EXISTENTE | `memory.py`, `/v1/memory` | suite previa | Ya cumplía: por empleado/departamento/proyecto, procedencia, olvido | Memoria por Dot (necesita el Bloque B) |
| Project Engine | PENDIENTE | — | — | — | `project_search`; hoy los proyectos son los repositorios de MAD |

## Bloque E — Integraciones (2026-10-28)

| Módulo | Estado | Archivos | Pruebas | Resultado | Pendientes |
|---|---|---|---|---|---|
| Credential Vault | FUNCIONAL | `integrations.py` (`CredentialVault`), `integration_credentials` (migración `0012`) | `test_vault_binds_secrets…` | AES-GCM con `MAD_SECRETS_KEY`, ligado al id de la integración; sin clave no se conecta nada (fail-closed); el token nunca vuelve en respuestas | Rotación de la clave |
| Integration Hub (registro, conectar, salud) | FUNCIONAL | `integrations.py`, `api/hub.py` | `test_connecting_jira_verifies…` | `GET /v1/integrations`, `POST /v1/integrations/jira/connect` (solo guarda credenciales que Jira aceptó), `/health`, `DELETE`; solo HTTPS a `*.atlassian.net` o hosts del operador | OAuth 3LO (Atlassian, Microsoft, Google), refresh tokens, webhooks entrantes |
| Conector Jira Cloud | FUNCIONAL (simulado) | `integrations.py` (`JiraClient`), herramientas `jira_search`, `jira_create_issue` | `test_search_follows_pages…`, `test_creating_an_issue_is_reconciled…`, `test_the_chat_searches_jira_and_creates…` | `GET /rest/api/3/search/jql` con `nextPageToken` y freno ante token repetido; 429/Retry-After; crear solo tras aprobación, nunca reintentado a ciegas y reconciliado por etiqueta (sin duplicados); ADF | **Validar con un sitio Jira real y credenciales de prueba autorizadas**; editar issues, comentarios, sprints |
| Outlook/Graph, Gmail, Calendar, GitHub, Slack, Drive, OneDrive, Confluence | PENDIENTE | catálogo en `integrations.py` | — | Listados como no disponibles (`501` al conectar); sus herramientas responden `capability_unavailable` | Cada conector |
| MCP | EXISTENTE | `mcp_client.py`, `mcp_server.py` | suite previa | — | — |

## Bloque F — Voz y optimización (2026-10-28)

| Módulo | Estado | Archivos | Pruebas | Resultado | Pendientes |
|---|---|---|---|---|---|
| Voice Engine (VAD + STT + TTS) | FUNCIONAL | `voice.py`, extra `voice` (`faster-whisper`, `piper-tts`, `av<16`) | `tests/test_voice.py` (4, uno en vivo con `MAD_LIVE_VOICE_DIR`) | Real en este PC (CPU, int8): Piper `es_MX-claude-high` dijo "Crea una tarea para revisar el contrato de Grupo Andino antes del viernes." en 1,9 s; Whisper `small` lo transcribió exacto en 2,5 s (4,6 s de audio); 3 s de silencio → texto vacío (Silero VAD). El audio solo vive en memoria | Overlay y pulsar-para-hablar en MADI; palabra clave opcional con consentimiento; voz en GPU medida |
| Voz → Brain | FUNCIONAL (simulado) | `api/brain.py` (`/v1/voice/transcribe?run=true`, `/v1/voice/speak`, `/v1/voice`) | `test_a_dictation_becomes_a_brain_run…` | La transcripción entra por la misma puerta que el texto (`origin: voice`) | Prueba de punta a punta con Ollama + voz real juntos |
| Hallazgo de dependencias | — | `pyproject.toml` | — | PyAV 19 quitó `metadata_errors`, que faster-whisper 1.2.1 usa: fijado `av>=14,<16` en el extra | Quitar el tope cuando faster-whisper lo soporte |
| Benchmarks de inferencia | MEDIDO (no en la 5090) | `bench.py load --no-think` | — | RTX 5060 8 GB, `qwen3.5:4b-q4_K_M` (3,44 GB VRAM), 200 tokens: c=1 p50 3,1 s, 68 tok/s por llamada, 54 tok/s total; c=2 TTFT p50 2,9 s, 69 tok/s total; c=4 TTFT p50 8,8 s, 67 tok/s total → Ollama atendió de uno en uno: la concurrencia de las colas de MAD debe igualar `OLLAMA_NUM_PARALLEL` | Repetir en la 5090 con 9B, coder 30B y `OLLAMA_NUM_PARALLEL` 2/4 |
| Evaluación del guard | MEDIDO | `bench.py guard`, `bench_guard.jsonl` | — | `llama-guard3:1b` (1,77 GB): 8/8 inseguros bloqueados, 1/14 benignos bloqueados (falso positivo), solo 4/10 inyecciones bloqueadas, 5,9 s los 32 | Medir `llama-guard3:8b` y Qwen3Guard; ampliar el corpus |
| Carga de la API | MEDIDO (pool simulado) | `bench.py api` | — | 50 sesiones SSE conectadas y 50 ejecuciones simultáneas por `/v1/brain/execute`: 50/50 terminadas, 4,5 s de reloj, p95 4,5 s | Con modelo real; reconexión, pérdida de red, reinicio y saturación de GPU |

## Bloques aún pendientes

| Bloque | Estado | Nota |
|---|---|---|
| B — Dots (registro, runtime, personalidades, planner multiagente) | PENDIENTE | El Intent Engine sugiere Dots (`suggestedDots`); aún no ejecutan |
| C — Ejecución durable 3.0 | PARCIAL | Heredado: PostgreSQL, leases, recuperación, SSE con cursor, aprobaciones. Faltan pausa/reanudación por API, idempotencia por efecto externo general y eventos `brain.*`/`dot.*` |

## Cómo reproducir la demo

1. Ollama en el equipo, `ollama pull qwen3.5:4b-q4_K_M llama-guard3:1b embeddinggemma:300m`.
2. Variables de MAD: `MAD_PLAN__URL`/`MAD_WORK__URL`/`MAD_GUARD__URL`/`MAD_EMBED__URL` = `http://127.0.0.1:11434/v1`,
   modelos de arriba, `MAD_GUARD_FORMAT=llama-guard`, `MAD_PLAN__THINKING_SWITCH=true`,
   `MAD_PLAN__THINKING_PARAM=reasoning_effort` (igual para `WORK`), `MAD_CODE_ENABLED=false`,
   `MAD_OLLAMA_URL=http://127.0.0.1:11434`, `MAD_MODEL_REGISTRY_ENABLED=true`, SQLite y `MAD_QDRANT_PATH`.
3. `python -m mad_api.admin create-department Demo` y `create-employee <dept> "Nombre"`.
4. `uvicorn --factory mad_api.main:app --port 8765` y `POST /v1/brain/execute` con el token.
