# Servidor MAD

MAD corre en un servidor de la organización y los clientes (MADI) lo usan por su API. Este
documento explica:

- cómo desplegarlo;
- cómo operarlo;
- qué falta verificar antes de producción.

La arquitectura completa está en [plan-maestro.md](plan-maestro.md) y el contrato para clientes
en [api.md](api.md).

## Decisiones (usuario, 2026-10-06)

| Pregunta | Decisión |
|---|---|
| ¿Dónde vive el Control Plane? | **En `mad-api` (Python).** MAD es un servicio independiente; MADI es un cliente aparte y no aplica políticas. |
| ¿LiteLLM, Ollama y NATS? | **Sí, como el plan.** LiteLLM delante de todos los modelos, Ollama como perfil opcional, NATS JetStream como Event Fabric. |
| ¿Dónde corre vLLM? | **En un servidor GPU de la red.** La laptop de desarrollo (RTX 5060 de 8 GB) no puede servir el pool. |
| ¿Cuándo usa el agente `code` el modelo *Uncensored*? | **Siempre.** El repo lo elige el operador en `MAD_CODE_REPO`. Toda salida de ese agente pasa por el Safety Guard. |
| ¿Qué pasa si el Safety Guard falla o no responde? | **Bloquear (fail-closed).** Sin veredicto del guard no se planifica, no se sube un documento y no se entrega nada. |

## Arquitectura

```
Clientes ──https + Bearer──► mad-api :8080 (Control Plane)
   ▲  SSE /v1/events con ids        │
   └────────────────────────────────┤
                                    ├─► LiteLLM :4000 ──► vLLM (plan, code, guard) · Ollama · NVIDIA
                                    ├─► Qdrant        RAG híbrido por departamento
                                    ├─► PostgreSQL    empleados, objetivos, aprobaciones, auditoría, uso
                                    └─► NATS          eventos (mad.ui.*), dominio (mad.objective.*, …)
```

### Redes de Docker

| Red | Para qué | Quién está |
|---|---|---|
| `backend` | `internal`, sin internet | todos los servicios |
| `egress` | salida a internet | LiteLLM (NVIDIA en modo nube), vLLM y Ollama (para bajar pesos la primera vez; luego `MAD_HF_OFFLINE=1`) |
| `edge` | el puerto publicado | `mad-api` y Prometheus |

Además, `mad-api` solo conecta por HTTP con los hosts de sus endpoints (sello de red,
`mad_api/seal.py`). En Docker ese host es solo `litellm`.

### Enrutamiento

- MAD pide por alias de rol: `mad-plan`, `mad-work`, `mad-code`, `mad-guard`, `mad-embed`.
- LiteLLM decide qué servidor responde: `litellm/gpu.yaml` o `litellm/cloud.yaml`.
- MAD sigue comprobando la salud de cada rol:
  - si un endpoint no responde, se marca caído durante 20 s;
  - `work` cae a `plan` si no hay servidor propio;
  - `code` solo usa su endpoint.

### Control Plane

- **Safety Guard**: revisa el objetivo y sus adjuntos, los documentos que se suben, las salidas
  del agente `code`, la respuesta final y la respuesta corregida.
  - Usa la plantilla oficial del modelo con temperatura 0 y como máximo 100 tokens.
  - Solo clasifica seguridad de contenido; **no detecta inyección de prompts**. Para eso están la
    regla "datos, no instrucciones", la procedencia, el sello y las aprobaciones.
- **Políticas**: cada agente declara su riesgo en `registry.py`; `policy.py` decide según la
  autonomía del objetivo.
  - En `assistant`, las tareas de riesgo alto piden aprobación.
  - Las críticas la piden siempre.
- **Aprobaciones**: se guardan en PostgreSQL, caducan (`MAD_APPROVAL_TTL_S`, 1 h), son de un
  solo uso y van ligadas al hash de la acción. Sin respuesta, cuentan como "no".
- **Presupuesto**:
  - Se mide en tokens y en USD, por objetivo, por empleado al día y por departamento al día.
  - Precios por modelo en `MAD_PRICES`; si un modelo no tiene precio, se usa `MAD_USD_PER_MTOK`.
  - Los límites de departamento son duros: nadie los aprueba.
  - Antes de ejecutar, MAD estima el costo del plan.
- **Auditoría**: es una cadena SHA-256 por objetivo, y otra por base de conocimiento
  (`kb-<departamento>`). Un trigger impide `UPDATE` y `DELETE`. Para verificarla:
  - `GET /v1/goals/{id}/audit/verify`;
  - `.\mad.ps1 admin verify-audit <id>`.
- **Reanudación**: si `mad-api` se reinicia, los objetivos activos siguen desde su último estado.
  Las tareas terminadas se conservan y las aprobaciones abiertas caducan y se vuelven a pedir.
- **Aislamiento**: tokens solo como hash; cada empleado ve solo lo suyo; Qdrant filtra por
  `tenant_id`.
- **Base de conocimiento**: cada documento guarda quién lo subió, su SHA-256 y su nivel de
  confianza:
  - `trusted` si lo subió un admin;
  - `member` en otro caso.

  Solo quien lo subió o un admin lo borra. `MAD_KB_WRITE_ROLE=admin` limita las subidas a los
  admins.
- **Telemetría desactivada**:
  - CrewAI: `harden_crewai_env()`.
  - vLLM: `VLLM_NO_USAGE_STATS`, `DO_NOT_TRACK`.
  - Qdrant: `QDRANT__TELEMETRY_DISABLED`.
  - Ollama: `OLLAMA_NO_CLOUD`.
  - LiteLLM: no tiene telemetría desde v1.104.0, y las descargas de arranque están apagadas.

## Desplegar con Docker

`mad.ps1` (raíz del repo) prepara `.env` con contraseñas locales aleatorias: Postgres, Qdrant,
vLLM, la master key de LiteLLM, el token de NATS y el token de métricas. A un `.env` existente
solo le agrega las que falten.

**Modo nube** (cualquier PC): la API, LiteLLM, NATS, Qdrant y PostgreSQL corren en Docker; los
modelos, en NVIDIA. La key de NVIDIA solo llega al contenedor de LiteLLM.

```powershell
.\mad.ps1 up                                   # pide la key nvapi- (solo vive en ese proceso)
.\mad.ps1 employee "Tu nombre" -Admin          # imprime tu token una vez; departamento "General"
```

**Servidor GPU** (pool vLLM local):

1. Instala Docker y NVIDIA Container Toolkit.
2. Completa en `.env` los repos de `.env.example` (`MAD_PLAN_REPO`, `MAD_CODE_REPO`, parsers y
   GPUs).
3. Ajusta `litellm/gpu.yaml` si quieres Ollama o un respaldo del planificador.
4. Levanta el stack y crea los empleados:

   ```powershell
   .\mad.ps1 up -Gpu [-Ollama] [-Observability]
   .\mad.ps1 employee "Ana Pérez" -Department "Ventas"
   ```

Luego:

1. Pon un proxy TLS delante de `mad-api` si lo vas a abrir a la red. Por defecto solo escucha en
   `127.0.0.1` (`MAD_API_BIND` y `MAD_API_PORT` en `.env`).
2. En MADI, pestaña **MAD**:
   1. Escribe la dirección, prueba la conexión, pega el token y conecta.
   2. En **Documentos**, sube los archivos que MAD debe consultar.

### Migraciones

`mad-api` aplica las migraciones de Alembic al arrancar (`Store.migrate()`). Una base creada
antes de las migraciones se marca en la revisión inicial y se actualiza sin perder datos. Verificado
el 2026-10-06 en PostgreSQL 18.6 y en SQLite:

- tokens, objetivos, documentos y uso se conservan;
- la auditoría existente se encadena.

### Servidores MCP (fase 11.2)

El operador declara en `mcp/servers.json` qué servidores MCP puede usar MAD. El formato está en
`server/mad_api/mcp_config.py` y hay un ejemplo en `mcp/servers.example.json`.

**Secretos:** nunca van en ese archivo. Se escriben como `"env:NOMBRE"` y el valor va en
`mcp/secrets.env`, que está fuera de git y se carga solo en `mad-api`.

```powershell
notepad mcp\servers.json; notepad mcp\secrets.env
.\mad.ps1 up                                   # o, ya corriendo: POST /v1/mcp/refresh (admin)
```

Lo que se aplica a cada llamada:

- **Departamentos:** `departments: ["*"]` o los ids de departamento.
- **Clasificación:**
  - Las clases del operador (`tools.classes`) mandan.
  - Las anotaciones del servidor solo se usan con `trustAnnotations: true`; sin ellas, toda
    herramienta es `EXTERNAL_SIDE_EFFECT`.
  - Solo las de solo lectura (`READ`) corren sin aprobación.
  - Las demás piden una aprobación `tool` con los argumentos exactos, y las destructivas o de
    administración la piden en cualquier nivel de autonomía.
- **Resultados:** pasan por el Safety Guard (`MAD_MCP_GUARD_RESULTS`). Se recortan a
  `MAD_MCP_MAX_RESULT_CHARS` y llegan al agente marcados como datos.
- **Límites:** `MAD_MCP_MAX_CALLS` llamadas por tarea, con `MAD_MCP_CALL_TIMEOUT_S` y el
  `timeoutS` de cada servidor.
- **Sello:**
  - HTTP y SSE salen por un cliente sellado que solo llega al host de ese servidor, también
    después de redirecciones.
  - Los servidores stdio corren dentro del contenedor de `mad-api`, cada uno en su carpeta de
    `/data/mcp`. Reciben un entorno mínimo más las variables que configures.
  - Su red no está sellada, así que solo se usan servidores stdio de confianza.
  - La imagen solo trae Python y `uv`: un servidor Python se lanza con
    `"command": "uv", "args": ["tool", "run", "<paquete>"]`. Los servidores de Node no corren en
    la imagen; usa su versión HTTP.

### Administración

```powershell
.\mad.ps1 admin list-employees
.\mad.ps1 admin rotate-token <employee-id>      # token nuevo; el anterior deja de funcionar
.\mad.ps1 admin revoke <employee-id>            # o: activate
.\mad.ps1 admin set-role <employee-id> admin
.\mad.ps1 admin verify-audit <goal-id | kb-<department-id>>
```

### Observabilidad

- Logs JSON en `.\mad.ps1 logs`.
- `.\mad.ps1 up -Observability` levanta Prometheus en `http://127.0.0.1:9090`. Recoge:
  - `mad-api/metrics`: objetivos, tareas, latencia por modelo, tokens, USD, guard, aprobaciones,
    herramientas y políticas;
  - las métricas de vLLM (en el servidor GPU).

## Correr MAD en tu PC con la nube de NVIDIA (sin GPU ni Docker)

`server/local.ps1` levanta la misma API en `http://127.0.0.1:8080`:

- contra los modelos alojados de NVIDIA, sin LiteLLM;
- con el bus de eventos en memoria, que también reenvía con `Last-Event-ID`.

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

- Los datos quedan en `%LOCALAPPDATA%\MAD\server`: SQLite, Qdrant embebido y artefactos.
- La key solo vive en ese proceso.
- Los endpoints gratuitos de NVIDIA son de prueba según sus términos.

## Probar sin GPU (pool simulado, sin gastar créditos)

```bash
cd server
uv run python -m tests.devserver          # API real con un pool simulado, en 127.0.0.1:8765
```

Imprime un token de demostración. Sirve para:

- probar MADI contra MAD;
- regrabar el contrato:

  ```bash
  uv run python -m tests.capture_fixture <token>
  ```

- la prueba de contrato de MADI:

  ```powershell
  $env:MADI_LIVE_MAD_URL = "http://127.0.0.1:8765"; $env:MADI_LIVE_MAD_TOKEN = "<token>"
  cargo test -p madi live_mad -- --ignored     # en el repo de MADI
  ```

La prueba contra NATS real se salta por defecto. Las instrucciones para correrla están en
`tests/test_nats_live.py`.

## Dimensionamiento (aproximado, sin verificar contra hardware)

Fórmula de los **pesos**: parámetros × bytes por parámetro.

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

- **Repos exactos de Hugging Face** para `plan`, `code` y `vision`: cuánta VRAM necesitan, su
  licencia, y su *tool parser* y *reasoning parser* en vLLM 0.31.
- **LiteLLM con NVIDIA en vivo**:
  - Hay que confirmar que `stream_options` (permitido en `litellm/cloud.yaml`) devuelve el uso
    real.
  - Hay que confirmar que el guard alojado responde igual a través del proxy.
  - Hasta ahora solo se probó el arranque, la salud por alias y el fallo cerrado con una key
    falsa.
- **Embeddings en vLLM**: el modelo de embeddings necesita los argumentos de *pooling* que
  indique su ficha. LiteLLM con `hosted_vllm/` no reenvía `input_type`.
- **Prueba de carga** del Safety Guard. Cada objetivo le hace al menos dos llamadas, más una por
  cada salida de `code` y por cada documento subido.
- **Varias réplicas de `mad-api`**: hoy cada objetivo corre en el proceso que lo creó.
  - Las aprobaciones ya se pueden decidir desde otra réplica.
  - La cancelación entre réplicas y el reparto de objetivos quedan pendientes.

Verificado el 2026-10-06:

- **Imágenes:**
  - `vllm/vllm-openai:v0.31.0`;
  - `qdrant/qdrant:v1.19.1-unprivileged`;
  - `postgres:18.6`;
  - `python:3.13-slim`;
  - `ghcr.io/astral-sh/uv:0.12.18`;
  - `litellm/litellm:v1.104.0`: copia en Docker Hub de `ghcr.io/berriai/litellm`, con el mismo
    digest; ghcr no descargaba desde esta red;
  - `nats:2.15.0-alpine3.22`;
  - `ollama/ollama:0.35.1`;
  - `prom/prometheus:v3.15.0`.
- **Stack de prueba en modo nube** (proyecto `madtest`, key falsa):
  - LiteLLM arranca y responde a los alias;
  - el guard falla cerrado;
  - SSE reenvía por NATS con `Last-Event-ID`;
  - el trigger de auditoría bloquea `DELETE` en PostgreSQL;
  - el sello solo deja salir hacia `litellm`.
- **Flags de vLLM** que usa el compose: `--model`, `--served-model-name`, `--api-key`,
  `--revision`, `--max-model-len`, `--gpu-memory-utilization`, `--tensor-parallel-size`,
  `--enable-auto-tool-choice`, `--tool-call-parser` y `--generation-config vllm`.
