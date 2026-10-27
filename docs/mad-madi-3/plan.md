# MAD + MADI 3.0 — Backlog priorizado y plan incremental

Cada fase se entrega como incrementos pequeños en `main` con: archivos tocados, migración,
API/eventos, pruebas ejecutadas, criterios de aceptación, riesgos, compatibilidad y rollback. El
seguimiento vive en la tabla "MAD + MADI 3.0" de `docs/roadmap-mad-madi-2.md` con los mismos
estados (IMPLEMENTED, IMPLEMENTED_UNVALIDATED, PARTIAL, PENDING, BLOCKED). Nada se marca hecho
sin evidencia.

## Decisiones que bloquean

| ADR | Pregunta | Bloquea |
|---|---|---|
| ADR-002 | ¿Qdrant (recomendado) o pgvector? | Fase 5 |
| ADR-003 | ¿NATS + PostgreSQL (recomendado) o añadir Redis? | Fase 2–3 |
| ADR-004 | ¿Qué guard local? | Fase 2 (sin guard, MAD no avanza) |
| ADR-007 | ¿Integraciones en servidor con `cryptography`? | Fase 8 |
| ADR-008 | ¿Voz en el cliente o en el servidor? | Fase 7 |
| ADR-009 | ¿Dependencias de documentos (python-docx, openpyxl, python-pptx, PDF)? | Fase 9 |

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
