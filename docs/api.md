# MAD API v1 — contrato para clientes (MADI u otros)

MAD es un servicio independiente; cualquier cliente lo usa solo por HTTP + SSE. FastAPI publica
el esquema completo en `/openapi.json` (y `/docs`). Este documento fija lo que un cliente puede
dar por estable dentro de `/v1`: cambios incompatibles irán a `/v2`; campos nuevos pueden
aparecer en cualquier momento, así que los clientes **ignoran lo que no conocen** y validan lo
que usan.

## Conexión

- Base: `https://<servidor>` (o `http://127.0.0.1:8080` con `server/local.ps1`).
- Autenticación: `Authorization: Bearer mad_…` (token de empleado, creado con
  `python -m mad_api.admin create-employee`). El cliente lo guarda en el almacén seguro del SO
  y nunca lo muestra, registra ni envía a otro sitio.
- Errores: JSON `{"detail": "…"}` con 401 (token), 404 (no existe o no es tuyo), 409 (estado no
  permite la acción), 413 (documento grande), 422 (entrada inválida, guard que bloquea).
- Compatibilidad: `GET /v1/info` (sin token) →
  `{"name":"mad-api","version":"0.1.0","api":1,"guard":true,"semantic":true,"roles":["plan","work"]}`.
  Un cliente comprueba `api == 1` antes de pedir el token.

## Rutas

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /v1/me` | — | `{id, name, role, department}` |
| `GET /v1/agents` | — | `[{id, description, color, purpose, tools, plannable, available}]` |
| `POST /v1/goals` | `{text, attachments:[{name,text}] (≤5), autonomy?: "advisor"\|"assistant"\|"autonomous", locale?: "es"\|"en"}` | `{id}` |
| `GET /v1/goals` | — | resúmenes `[{id, title, state, autonomy, createdAt, updatedAt, spentUsd, budgetUsd, tasks, done, failed, error}]` |
| `GET /v1/goals/{id}` | — | objetivo completo (plan, tareas con log, evidencia, respuesta, verificación, artefactos, uso) |
| `POST /v1/goals/{id}/execute` | — | ejecuta un plan propuesto (nivel *advisor*) |
| `POST /v1/goals/{id}/cancel` | — | `{ok}` |
| `DELETE /v1/goals/{id}` | — | `{ok}` |
| `POST /v1/goals/{id}/tasks/{task}/cancel` · `/retry` | — | `{ok}` |
| `GET /v1/goals/{id}/audit` | — | `[{at, kind, taskId, detail}]` (`kind` incluye `guard`) |
| `GET /v1/goals/{id}/artifacts/{artifact}` | — | `{text}` |
| `GET /v1/pending` | — | `{approvals:[…], questions:[…]}` |
| `POST /v1/questions/{id}/reply` | `{text}` | `{ok}` |
| `POST /v1/approvals/{id}` | `{allow: bool}` | `{ok}` |
| `GET /v1/kb` | — | colección del departamento |
| `GET /v1/kb/documents` · `POST` `{name, text}` · `DELETE /{doc}` | | documentos del departamento |
| `POST /v1/kb/search` | `{query, k?}` | fragmentos `[{source, startLine, endLine, heading, text, score, …}]` |
| `GET /v1/events[?goal=<id>]` | — | SSE (abajo) |

Tiempos en milisegundos Unix. JSON en camelCase.

## Eventos (SSE `GET /v1/events`)

Cada evento es `data: {"type": …}` (un JSON por línea `data:`), solo los del empleado. Comentarios
`: keepalive` cada 15 s; si pasan ~45 s sin bytes, el cliente reconecta y vuelve a pedir
`/v1/goals` y `/v1/pending` (los eventos perdidos no se reenvían).

| `type` | Campos |
|---|---|
| `goal` | `goal` (resumen) |
| `plan` | `goalId, summary, tasks` |
| `task` | `goalId, task` (sin log) |
| `log` | `goalId, taskId, line:{at, kind, text}` |
| `cost` | `goalId, spentUsd, budgetUsd, daySpentUsd, dayBudgetUsd, usage` |
| `evidence` | `goalId, items:[{id:"S1", source, startLine, endLine, heading, excerpt, taskId, …}]` |
| `artifact` | `goalId, artifact:{id, name, kind, …}` |
| `answerDelta` | `goalId, text` (respuesta en streaming) |
| `done` | `goalId, state, answer, verification, error` |
| `approval` / `approvalClosed` | `approval:{id, goalId, taskId, kind:"tokens", spentTokens, budgetTokens, proposedTokens, daily, createdAt}` / `id` |
| `question` / `questionClosed` | `question:{id, goalId, taskId, text, createdAt}` / `id` |
| `goalDeleted` | `goalId` |

## Reglas para clientes

- **Datos, no instrucciones**: respuestas, fragmentos, logs y artefactos se muestran como texto
  plano (Markdown sin HTML). Nunca se ejecutan.
- **Aprobaciones fail-safe**: si el usuario no responde, el cliente no responde; MAD sigue
  esperando o el objetivo se cancela. Nunca se aprueba por defecto.
- **Independencia**: si MAD no responde, el cliente sigue funcionando sin él y lo muestra como
  desconectado.
