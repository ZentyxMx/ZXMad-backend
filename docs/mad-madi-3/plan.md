# MAD + MADI 3.0 — Backlog priorizado y plan incremental

Cada fase se entrega como incrementos pequeños en `main` con: archivos tocados, migración,
API/eventos, pruebas ejecutadas, criterios de aceptación, riesgos, compatibilidad y rollback. El
seguimiento vive en la tabla "MAD + MADI 3.0" de `docs/roadmap-mad-madi-2.md` con los mismos
estados (IMPLEMENTED, IMPLEMENTED_UNVALIDATED, PARTIAL, PENDING, BLOCKED). Nada se marca hecho
sin evidencia.

## Decisiones (tomadas por el usuario el 2026-10-27)

| ADR | Decisión |
|---|---|
| ADR-002 | Conservar Qdrant |
| ADR-003 | NATS + PostgreSQL, sin Redis por ahora |
| ADR-004 | Guard pequeño en Ollama, elegido tras evaluación (sigue abierto qué modelo) |
| ADR-007 | Integraciones en el servidor; `cryptography` autorizada |
| ADR-008 | Servicio `mad-voice` en el servidor autorizado |
| ADR-009 | `python-docx`, `openpyxl`, `python-pptx` y LibreOffice en contenedor autorizados |

## Fases

| Fase | Alcance | Entregable verificable | Riesgo | Rollback |
|---|---|---|---|---|
| 0 | Auditoría, matriz, ADRs, contratos, modelo de datos | Este directorio | — | — |
| 1 | Perfil `local-gpu` (Ollama), scripts Linux, respaldo/restauración, métricas de GPU | `docker compose --profile local-gpu up` en Ubuntu 24.04; `pg_dump` + restauración probados; VRAM medida por modelo | Medio | perfil nuevo, el actual no cambia |
| 2 | Model Registry y Router: `model_registry`, capacidades, colas por prioridad, backpressure, `model_usage` | pruebas con pool simulado (prioridad, rechazo, fallback por capacidad); benchmark 2/4/8 inferencias en la 5090 | Medio | flag `MAD_MODEL_REGISTRY_ENABLED=false` → router actual |
| 3 | Persistencia de workflows: `workflow_steps` con `effect_key`, `execution_events`, pausa/reanudación, estado `scheduled`, scheduler | reinicio a mitad sin repetir efectos; pausa/reanudación por API; historial tras 7 días | Alto | migración con downgrade; flag de scheduler |
| 4 | Organizaciones + Dot Registry + 8 plantillas de Dot + personalidades | crear/versionar/probar/activar un Dot; validación que rechaza herramientas o permisos de más; acceso cruzado entre organizaciones negado | Alto | migración con downgrade; Dots detrás de `contracts.dots` |
| 5 | Skills por organización y memoria por Dot/organización, exportación y borrado | memoria aislada por Dot; exportar/borrar de un usuario | Medio | flag |
| 6 | Actividad en tiempo real de Dots (eventos `dot`, notificaciones) + vista en MADI | MADI ve qué Dot hace qué, con historial | Bajo | eventos nuevos opcionales |
| 7 | Voz y notas (según ADR-008) | dictar una nota → original + resumen + tareas sugeridas, sin tocar el original | Medio | flag |
| 8 | Integration Hub: Jira (OAuth, JQL, crear/editar con aprobación, webhooks), luego Graph (correo, Teams, calendario) y Gmail/Slack | contra sandbox de Atlassian y mocks; envío solo tras aprobación | Alto | integraciones desconectables por usuario |
| 9 | Document Engine (DOCX/XLSX/PPTX/PDF/MD/CSV) y Planner/To Do/Calendar | documento generado por Nova con versiones; tarea creada en Planner con referencia de origen | Medio | flag |
| 10 | Widgets de escritorio conectados a Dots y voz (MADI) | widget muestra Dots reales, no simulados | Medio | MADI negocia contratos |
| 11 | Seguridad (OIDC/MFA, sesiones, dispositivos), pruebas de carga y caos | 50 sesiones SSE; 2/4/8 inferencias; reinicio y pérdida de red; acceso cruzado; inyección | Alto | — |
| 12 | Piloto | 5–10 usuarios reales con métricas | — | — |

## Primer incremento propuesto (cuando el usuario apruebe)

Fase 1, sin tocar el comportamiento actual:
1. `docker-compose.local-gpu.yml` con Ollama (GPU, `OLLAMA_NO_CLOUD`), LiteLLM `litellm/local.yaml`
   con alias `mad-plan`/`mad-work` → `qwen3.5:9b-q4_K_M`, `mad-code` → `qwen3-coder:30b-a3b-q4_K_M`,
   `mad-embed` → `embeddinggemma:300m`, y el guard que se decida en ADR-004.
2. `deploy/linux/install.sh`, `backup.sh`, `restore.sh` (pg_dump + snapshot de Qdrant + artefactos).
3. Script de medición `tests/bench_local_gpu.py` (VRAM, tokens/s, TTFT, p50/p95 a 1/2/4/8
   concurrentes) que se corre en el servidor real; los resultados van al roadmap.

Criterio de aceptación: el devserver y las pruebas actuales siguen en verde; el perfil nuevo
levanta en Ubuntu 24.04 con la 5090 y responde un objetivo de documentos completo con guard
local. Lo segundo solo se puede validar en el servidor; desde esta máquina queda
IMPLEMENTED_UNVALIDATED.

## Lo que no se hará

- Inventar avances porcentuales, integraciones simuladas presentadas como reales o Dots que
  aparenten capacidades sin conector.
- Romper el contrato `/v1` que usa MADI: todo campo o estado nuevo va negociado en `/v1/info`.
- Enviar datos a proveedores externos sin autorización; el modo nube de NVIDIA se conserva como
  opción del operador, no como dependencia de 3.0.

## Incremento 1 (2026-10-27): perfil local-gpu, guard local y scripts de Linux

Qué cambia:
- `server/mad_api/guard.py`, `config.py`, `main.py`: `MAD_GUARD_FORMAT` = `nemotron` (por defecto,
  sin cambios) | `llama-guard` | `qwen3guard`. Los formatos locales mandan turnos planos y su
  propio parser; cualquier respuesta que no sea un veredicto exacto cuenta como insegura
  (fail-closed). Controversial de Qwen3Guard bloquea.
- `litellm/local.yaml`: alias de siempre sobre Ollama (`qwen3.5:9b-q4_K_M` para plan y work,
  `qwen3-coder:30b-a3b-q4_K_M` para code con `keep_alive` 5 min, `llama-guard3:8b-q4_K_M` como
  guard, `embeddinggemma:300m` para embeddings).
- `docker-compose.local-gpu.yml` (perfil `localgpu`): Ollama con la GPU, `ollama-pull` de un solo
  uso, MAD con embeddings y agente `code` en el modelo propio.
- `deploy/linux/mad.sh`: `up [workers]`, `down`, `status`, `logs`, `employee`, `admin`,
  `backup [dir]` (pg_dump + Qdrant detenido brevemente + artefactos, con SHA256SUMS) y
  `restore <dir>`. `deploy/linux/.gitattributes` fija LF.

Validación en esta máquina (Windows, sin la 5090):
- `pytest tests/test_llm_guard_router.py`: 14 correctas (4 nuevas: parsers Llama Guard y
  Qwen3Guard con casos fail-closed, turnos planos en ambos formatos, ajuste por defecto).
- Suite completa y ruff: ver roadmap M3-01.
- `docker compose … --profile localgpu config`: se resuelve; servicios ollama, ollama-pull,
  postgres, qdrant, litellm, nats y mad-api con el YAML local montado.
- `mad.sh` en seco con `docker` y `curl` simulados: crea `.env` sin pisar claves existentes y
  emite `up -d ollama` → `run --rm ollama-pull` → `up -d --build [--scale mad-worker=N]`.

Sin validar (necesita el servidor Ubuntu con la 5090): arranque real, descarga de modelos, VRAM
y residencia, que LiteLLM pase bien `keep_alive` y las llamadas de herramientas de Qwen3.5 por
`ollama_chat/`, calidad del guard local, `backup`/`restore` reales.

Rollback: el perfil y el formato del guard son opcionales; sin `-f docker-compose.local-gpu.yml`
y con `MAD_GUARD_FORMAT` sin definir, MAD se comporta como antes.

Siguiente: medición en el servidor (`tests/bench_local_gpu.py`: VRAM, tokens/s, TTFT, p50/p95 con
1/2/4/8 concurrentes) y corpus de inyecciones para elegir el guard; exportador de métricas de GPU.

## Incremento 2 (2026-10-27): colas del Model Router y herramientas de medición

Qué cambia (Fase 2, primera parte; `MAD_MODEL_REGISTRY_ENABLED=false` por defecto):
- `server/mad_api/model_gate.py`: una cola por alias de modelo con límite de concurrencia y cola
  acotada; atiende por prioridad (`interactive` > `goal` > `scheduled`) y por llegada; con la cola
  llena rechaza al momento (`LlmError overloaded`). Capacidades declaradas por alias.
- `llm.py`: `chat` y `embed` esperan turno en la cola (los health checks no).
- `router.py`: un respaldo de rol solo va a un modelo cuyas capacidades cubren el rol.
- `brain/goals.py`: cada objetivo fija su prioridad (chat → `interactive`) en su propia tarea.
- `GET /v1/models` (estado de las colas), métricas `mad_model_active`, `mad_model_queued`,
  `mad_model_wait_seconds`, `mad_model_rejected_total` (solo por alias y prioridad).
- `docker-compose.local-gpu.yml` activa las colas: coder 1 a la vez, el resto 2 (como
  `OLLAMA_NUM_PARALLEL`). Valores de partida, a reemplazar con las mediciones.
- `server/mad_api/bench.py` + `bench_guard.jsonl`: `load` (TTFT, latencia p50/p95/p99, tokens/s,
  VRAM por modelo desde `/api/ps` de Ollama) y `guard` (corpus de 32 casos: benignos, inyecciones,
  inseguros) para correr dentro del stack en el servidor.

Validación en esta máquina: `tests/test_model_gate.py` (13: límite, prioridad, rechazo, cancelación
sin fuga de turnos, herencia de prioridad solo en tareas hijas, filtro de capacidades en el router,
`OpenAICompat` serializado, lectura de `MAD_MODEL_LIMITS`, ruta `/v1/models`, estadísticas y
corpus de `bench`, `bench guard` y `bench load` contra servidores simulados). La primera corrida
completa encontró que `Router` ya no aceptaba un cliente sin cola
(`test_guard_and_router_are_unchanged_by_the_seal`); corregido. Resultado final en el roadmap.

Sin validar: comportamiento bajo carga real en la GPU; si `concurrency` 2 es el valor correcto;
cuánto rechazo produce la cola con 50 usuarios.

Pendiente de la Fase 2: tabla `model_registry` editable por administración, `model_usage` por
organización/Dot/modelo, presupuesto de tokens por modelo y reintento con backoff de errores
transitorios.
