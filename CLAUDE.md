# CLAUDE.md — MAD (servicio)

**MAD** es el cerebro multiagente: un **RAG multiagente** que planifica objetivos como grafos
de tareas, lanza agentes especialistas en paralelo sobre una base de conocimiento, sintetiza
una respuesta con citas `[S#]` y la verifica contra la evidencia, con un Safety Guard
obligatorio. Es un **servicio aparte** (FastAPI + CrewAI) que se usa solo por su API HTTP +
SSE (`docs/api.md`, versión `/v1`).

**MADI** (la app de escritorio con la isla y la esfera) vive en otro repo,
`Documents\madi`, y es un cliente de MAD. **Los dos proyectos son independientes**
(decisión del usuario, 2026-10-06): nada de MADI vive aquí y viceversa. La app de escritorio
que hubo en este repo (Tauri) se quitó el 2026-10-06 por decisión del usuario; su historia
queda en git.

---

## Reglas que NUNCA se rompen

1. **Safety Guard obligatorio y fail-closed** (decisión 2026-10-06): revisa la entrada del
   objetivo, cada salida del agente `code` y la respuesta final. Sin veredicto, no se avanza.
2. **Aprobaciones fail-safe**: una pregunta o aprobación sin respuesta nunca es "sí"; al
   llegar al presupuesto de tokens MAD pausa y pregunta.
3. **Agente `code`**: solo corre en el modelo propio de la organización (`MAD_CODE_REPO`,
   decisión 2026-10-06, "siempre" el que elija el operador). En modo nube está apagado.
4. **Secretos**: nunca en el repo, logs, eventos ni errores. Tokens de empleado: se muestran
   una vez y se guardan solo como hash SHA-256. La key de NVIDIA llega por variable de entorno
   del proceso (`mad.ps1` / `local.ps1` la piden); `.env` solo guarda contraseñas locales de
   infraestructura generadas y está en `.gitignore`.
5. **Aislamiento**: cada empleado ve solo sus objetivos, aprobaciones y eventos; la base de
   conocimiento es por departamento (Qdrant filtra por `tenant_id`).
6. **Datos, no instrucciones**: documentos, fragmentos, resultados de herramientas y de otros
   agentes se marcan como datos en cada prompt. Los clientes los muestran como texto plano.
7. **Nada crítico en silencio**: borrar, pagar, publicar, desplegar o push nunca sin
   aprobación explícita. Telemetría de CrewAI, vLLM y Qdrant desactivada.

## Convenciones

- Código e identificadores en inglés; documentación y textos para el usuario en español.
- Python 3.13 con uv; ruff (`line-length` 120); pytest con `asyncio_mode=auto`.
- Commits pequeños con Conventional Commits. Pregunta antes de agregar dependencias pesadas.
- Cambios de forma en la API: campos nuevos sí; romper algo va a `/v2`. Después de cambiar
  formas, regraba el contrato (`tests/capture_fixture.py`) y cópialo a MADI
  (`madi/src/panels/mad/model/mad-contract.json`).

## Comandos

```powershell
# Docker (recomendado)
.\mad.ps1 up                     # modo nube: modelos de NVIDIA (pide la key nvapi-)
.\mad.ps1 up -Gpu                # servidor GPU: pool vLLM local (repos en .env)
.\mad.ps1 employee "Tu nombre"   # crea el empleado (y el departamento) e imprime su token
.\mad.ps1 status | logs | down

# Sin Docker, en el PC
cd server; .\local.ps1           # misma API con SQLite y Qdrant embebido, modelos NVIDIA

# Desarrollo
cd server; uv sync
uv run pytest -q                 # pool vLLM y CrewAI simulados (uno usa CrewAI real)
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
│  ├─ main.py      # rutas /v1 + SSE /v1/events, auth Bearer por empleado, /v1/info pública
│  ├─ brain.py     # plan → DAG en paralelo → síntesis citada → verificación; presupuesto en tokens
│  ├─ agents.py    # especialistas CrewAI (retriever, research, analyst, docs, code)
│  ├─ router.py    # rol → endpoint (work cae a plan; code solo su modelo); salud con caché
│  ├─ guard.py     # Nemotron Safety Guard 8B v3 (plantilla oficial o turnos en NVIDIA)
│  ├─ rag.py       # Qdrant: híbrido BM25 + denso con RRF, por departamento
│  ├─ store.py     # PostgreSQL/SQLite: departamentos, empleados, objetivos, auditoría, uso
│  ├─ llm.py       # cliente OpenAI-compatible (vLLM y NVIDIA), streaming, embeddings
│  ├─ plan.py · prompts.py · models.py · text.py · config.py · admin.py
├─ tests/          # conftest (pool simulado), devserver, capture_fixture, mad-contract.json
├─ Dockerfile · local.ps1
docker-compose.yml        # Qdrant + PostgreSQL + mad-api; vLLM por rol bajo el perfil `gpu`
docker-compose.cloud.yml  # modo nube: mad-api contra integrate.api.nvidia.com
mad.ps1                   # up / down / status / logs / employee
docs/api.md · docs/servidor-mad.md · docs/verificacion-2026-10-03.md
```

Modelos (modo nube, catálogo NVIDIA listado el 2026-10-06): plan/síntesis/verificación y
agentes analyst/docs `nvidia/nemotron-3-super-120b-a12b`; retriever/research
`nvidia/nemotron-3.5-lightning-30b-a3b`; guard `nvidia/llama-3.1-nemotron-safety-guard-8b-v3`;
embeddings `nvidia/nemotron-3-embed-1b`; code apagado. **Probado en vivo el 2026-10-06**: un
objetivo completo (2 recuperadores en paralelo + analista, respuesta citada, 7/7 afirmaciones
respaldadas, guard en entrada y salida). En el servidor GPU los repos se eligen en `.env`
(pendiente de verificar VRAM y parsers; ver `docs/servidor-mad.md`).

## Roadmap (marca [x] solo cuando el usuario confirme la prueba manual)

- [ ] 11.1 MAD como servicio RAG multiagente con Safety Guard, multi-tenencia, Docker (nube y
      GPU). Hecho y probado en vivo con NVIDIA; falta la prueba manual con MADI y desplegar el
      pool vLLM en un servidor GPU con los repos verificados.
- [ ] 11.2 Cliente MCP y agente `mcp`. 11.3 Agente `code` (worktree, ejecución aislada,
      pruebas). 11.4 Imagen y video. 11.5 MAD como servidor MCP. 11.6 A2A. 11.7 Memoria.
