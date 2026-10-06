# Servidor MAD (mad-api + pool vLLM)

MAD corre en un servidor de la organización y MADI es su cliente. Este documento explica
cómo desplegar ese servidor, cómo conectarle MADI y qué falta verificar antes de usarlo en
producción.

## Decisiones (usuario, 2026-10-06)

| Pregunta del Master Plan (§7) | Decisión |
|---|---|
| ¿mad-api convive con el cerebro de Rust o lo reemplaza? | **Lo reemplaza.** MAD corre en el servidor (FastAPI + CrewAI) y MADI es su cliente. El cerebro local de Rust sigue disponible si se apaga el servidor en Ajustes. |
| ¿Dónde corre vLLM? | **En un servidor GPU de la red.** La laptop de desarrollo (RTX 5060 de 8 GB) no puede servir el pool. |
| ¿Cuándo usa el agente `code` el modelo *Uncensored*? | **Siempre.** El repo lo elige el operador en `MAD_CODE_REPO`; MAD no fija ninguno. Toda salida de ese agente pasa por el Safety Guard. |
| ¿Qué pasa si el Safety Guard falla o no responde? | **Bloquear (fail-closed).** Sin veredicto del guard no se planifica ni se entrega nada. |

## Arquitectura

```
MADI (escritorio)  ──https + Bearer token──►  mad-api (FastAPI, :8080)
   ▲   SSE /v1/events (relevado a madi:mad)        │
   └───────────────────────────────────────────────┤
                                                   ├─► vllm-plan    (plan, síntesis, verificación, analyst/docs)
                                                   ├─► vllm-code    (agente code)
                                                   ├─► vllm-guard   (Nemotron Safety Guard 8B v3, obligatorio)
                                                   ├─► vllm-vision / vllm-embed (perfiles opcionales)
                                                   ├─► Qdrant       (RAG híbrido por departamento)
                                                   └─► PostgreSQL   (departamentos, empleados, objetivos, auditoría, uso)
```

- **Enrutamiento** (`server/mad_api/router.py`): `work` cae a `plan` si no hay servidor
  propio; `code` solo usa su endpoint. Si un endpoint no responde, se marca caído durante
  20 s.
- **Safety Guard** (`server/mad_api/guard.py`) revisa tres cosas: el objetivo y los
  adjuntos antes de planificar, cada salida del agente `code` y la respuesta final.
  - Usa la plantilla oficial del modelo con temperatura 0 y como máximo 100 tokens.
  - El texto largo se revisa en trozos.
  - El guard solo clasifica seguridad de contenido; **no detecta inyección de prompts**. La
    regla "datos, no instrucciones" sigue aplicando en cada prompt.
- **Aislamiento**:
  - Cada empleado autentica con su token. En la base solo se guarda el hash SHA-256.
  - Un empleado solo ve sus objetivos, aprobaciones y eventos.
  - La base de conocimiento se comparte dentro del departamento: Qdrant filtra por
    `tenant_id`.
- **Presupuesto en tokens**, no en USD. Por defecto el tope es 400 000 tokens por objetivo
  y 4 000 000 por empleado al día (`MAD_GOAL_TOKEN_BUDGET`, `MAD_DAILY_TOKEN_BUDGET`). Al
  llegar al tope, MAD pausa y pregunta con una tarjeta de aprobación de tipo `tokens`.
- **Telemetría desactivada** en:
  - CrewAI: `harden_crewai_env()`;
  - vLLM: `VLLM_NO_USAGE_STATS` y `DO_NOT_TRACK`;
  - Qdrant: `QDRANT__TELEMETRY_DISABLED`.

## Desplegar

1. En el servidor GPU, con Docker y NVIDIA Container Toolkit instalados:
   ```bash
   cp .env.example .env    # completa todos los valores obligatorios
   docker compose up -d    # añade --profile vision / --profile embed si los usas
   ```
2. Crea los departamentos y los empleados. El token se muestra una sola vez; entrégalo a la
   persona por un canal seguro.
   ```bash
   docker compose exec mad-api python -m mad_api.admin create-department "Ventas"
   docker compose exec mad-api python -m mad_api.admin create-employee <department-id> "Ana Pérez" --email ana@empresa.com
   ```
3. Pon un proxy TLS delante de `mad-api`. Por defecto el puerto solo escucha en
   `127.0.0.1` (`MAD_API_BIND`). MADI rechaza `http://` salvo para un servidor en el mismo
   equipo.
4. En MADI, ve a **Ajustes › Servidor MAD de la organización**: pon la dirección, pega el
   token y activa "Usar el servidor MAD". La pestaña MAD muestra el estado de la conexión y
   el nombre del empleado.

Los documentos de la base de conocimiento se suben con `POST /v1/kb/documents` (la UI de
MADI todavía no tiene un botón para subirlos).

## Correr MAD en tu PC con la nube de NVIDIA (sin GPU ni Docker)

Mientras no haya servidor GPU, `server/local.ps1` levanta la misma API en
`http://127.0.0.1:8080` contra los modelos alojados de NVIDIA:

| Rol | Modelo (catálogo NVIDIA, listado el 2026-10-06) |
|---|---|
| plan / síntesis / verificación | `nvidia/nemotron-3-super-120b-a12b` |
| work (recuperadores) | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| Safety Guard (fail-closed) | `nvidia/llama-3.1-nemotron-safety-guard-8b-v3` |
| embeddings | `nvidia/nemotron-3-embed-1b` |
| code | **apagado** (`MAD_CODE_ENABLED=false`): por decisión solo corre en el modelo propio |

```powershell
cd server
.\local.ps1 admin create-department "Mi equipo"         # una vez
.\local.ps1 admin create-employee <department-id> "Tu nombre"   # guarda el token que imprime
.\local.ps1                                              # pide la key nvapi- y arranca
```

Datos en `%LOCALAPPDATA%\MAD\server` (SQLite, Qdrant embebido, artefactos). La key solo vive en
ese proceso. Los endpoints gratuitos de NVIDIA son de prueba según sus términos. Endpoints con
`api="nvidia"`: embeddings con `input_type`/`truncate` y el guard alojado recibe turnos
user/assistant (arma él su plantilla). Verificación en vivo pendiente con tu key:
`$env:MAD_LIVE_NVIDIA_KEY = "<key>"; uv run pytest tests/test_live_nvidia.py -q -s`.

El contrato para clientes (MADI) está en [api.md](api.md).

## Probar sin GPU (pool simulado, sin gastar créditos)

```bash
cd server
uv run python -m tests.devserver          # API real con un pool simulado, en 127.0.0.1:8765
```

Imprime un token de demostración que puedes usar desde MADI con la URL
`http://127.0.0.1:8765`. También sirve para la prueba de contrato de Rust:

```powershell
$env:MADI_LIVE_MAD_URL = "http://127.0.0.1:8765"; $env:MADI_LIVE_MAD_TOKEN = "<token>"
cargo test -p madi live_server -- --ignored --nocapture
```

Si cambian las formas de los datos del servidor, regenera el fixture del frontend con
`uv run python -m tests.capture_fixture <token>`.

## Dimensionamiento (aproximado, sin verificar contra hardware)

Fórmula de las **pesos**: parámetros × bytes por parámetro.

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

- **Repos exactos de Hugging Face** para `plan`, `code` y `vision`: cuánta VRAM necesitan,
  su licencia, y su *tool parser* y *reasoning parser* en vLLM 0.31. La investigación del
  2026-10-04 no pudo confirmarlos, por eso son variables de `.env`.
- **Embeddings en vLLM**: el modelo de embeddings necesita los argumentos de *pooling* que
  indique su ficha, en `MAD_EMBED_VLLM_ARGS`.
- **Prueba de carga** del Safety Guard. Cada objetivo le hace al menos dos llamadas, más
  una por cada salida de `code`.

Verificado el 2026-10-06:

- Existen las imágenes `vllm/vllm-openai:v0.31.0`, `qdrant/qdrant:v1.19.1-unprivileged`,
  `postgres:18.6`, `python:3.13-slim` y `ghcr.io/astral-sh/uv:0.12.18`.
- Existen los flags de vLLM que usa el compose: `--model`, `--served-model-name`,
  `--api-key`, `--revision`, `--max-model-len`, `--gpu-memory-utilization`,
  `--tensor-parallel-size`, `--enable-auto-tool-choice`, `--tool-call-parser` y
  `--generation-config vllm`. Este último hace que vLLM use sus valores por defecto en vez
  del `generation_config` del modelo.
