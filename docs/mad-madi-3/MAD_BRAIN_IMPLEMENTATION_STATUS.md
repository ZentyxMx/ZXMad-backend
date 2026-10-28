# MAD 3.0 Brain — estado de implementación

Fuente de verdad del avance del cerebro de MAD 3.0 (prompt "Implementación real — MAD 3.0 AI Brain").
Estados: **FUNCIONAL** (probado con pruebas automáticas y con modelo real), **IMPLEMENTADO** (pruebas
automáticas, sin prueba con modelo real), **PARCIAL**, **PENDIENTE**. Nada se marca funcional sin
evidencia. Última actualización: 2026-10-28.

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

`pytest` completo: 414 correctas, 7 omitidas (NVIDIA y NATS en vivo); `ruff check` y `ruff format --check` limpios.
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

## Bloques siguientes

| Bloque | Estado | Nota |
|---|---|---|
| B — Dots (registro, runtime, personalidades, planner multiagente) | PENDIENTE | El Intent Engine ya sugiere Dots (`suggestedDots`); falta que ejecuten |
| C — Ejecución durable (checkpoints por efecto, pausa/reanudación, eventos `brain.*`/`dot.*`) | PARCIAL | Heredado del motor de objetivos: PostgreSQL, leases, recuperación, SSE con cursor, aprobaciones. Faltan pausa/reanudación por API, idempotencia por efecto externo y nombres de eventos 3.0 |
| D — Conocimiento, memoria, documentos, automatizaciones | PARCIAL | Conocimiento citado y memoria ya existen (Qdrant); notas y tareas nuevas. Faltan Document Engine, automatizaciones y API de notas |
| E — Integraciones | PENDIENTE | Herramientas declaradas como no disponibles |
| F — Voz y optimización | PARCIAL | Colas por modelo y `mad_api.bench`; voz pendiente; sin benchmarks en la 5090 |

## Cómo reproducir la demo

1. Ollama en el equipo, `ollama pull qwen3.5:4b-q4_K_M llama-guard3:1b embeddinggemma:300m`.
2. Variables de MAD: `MAD_PLAN__URL`/`MAD_WORK__URL`/`MAD_GUARD__URL`/`MAD_EMBED__URL` = `http://127.0.0.1:11434/v1`,
   modelos de arriba, `MAD_GUARD_FORMAT=llama-guard`, `MAD_PLAN__THINKING_SWITCH=true`,
   `MAD_PLAN__THINKING_PARAM=reasoning_effort` (igual para `WORK`), `MAD_CODE_ENABLED=false`,
   `MAD_OLLAMA_URL=http://127.0.0.1:11434`, `MAD_MODEL_REGISTRY_ENABLED=true`, SQLite y `MAD_QDRANT_PATH`.
3. `python -m mad_api.admin create-department Demo` y `create-employee <dept> "Nombre"`.
4. `uvicorn --factory mad_api.main:app --port 8765` y `POST /v1/brain/execute` con el token.
