# MAD API v1 — contrato para clientes (MADI u otros)

MAD es un servicio independiente y cualquier cliente lo usa solo por HTTP + SSE. FastAPI publica
el esquema completo en `/openapi.json` (y en `/docs`).

Este documento fija lo que un cliente puede dar por estable dentro de `/v1`:

- los cambios incompatibles irán a `/v2`;
- pueden aparecer campos nuevos en cualquier momento, así que los clientes **ignoran lo que no
  conocen** y validan lo que usan.

El contrato grabado está en `server/tests/mad-contract.json`.

## Conexión

### Base y autenticación

- **Base:** `https://<servidor>`, o `http://127.0.0.1:8080` con `server/local.ps1`.
- **Autenticación:** `Authorization: Bearer mad_…`, el token del empleado.
  - Se crea con `python -m mad_api.admin create-employee`.
  - **Caduca** (`MAD_TOKEN_TTL_DAYS`, 90 días por defecto); `GET /v1/me` → `tokenExpiresAt`.
  - Se puede rotar o revocar.
  - El cliente lo guarda en el almacén seguro del sistema operativo y nunca lo muestra, registra
    ni envía a otro sitio.
- **Límite:** `MAD_RATE_LIMIT_PER_MIN` peticiones por minuto por empleado (240 por defecto).

### Errores

JSON `{"detail": "…"}` con estos códigos:

| Código | Cuándo |
|---|---|
| 401 | token inválido, caducado o revocado |
| 403 | la política no lo permite (base de conocimiento) |
| 404 | no existe o no es tuyo |
| 409 | el estado no permite la acción |
| 413 | documento grande |
| 422 | entrada inválida, o el guard bloquea |
| 429 | demasiadas peticiones |

### Compatibilidad

`GET /v1/info` (sin token) devuelve:

```json
{"name":"mad-api","version":"0.2.0","api":1,"guard":true,"semantic":true,"roles":["plan","work"],
 "events":"nats","resync":true,"approvalTtlS":3600,"mcp":1,"repos":1,
 "media":{"image":true,"video":true,"vision":true}}
```

Un cliente comprueba `api == 1` antes de pedir el token. `resync: true` (desde 2026-10-11): al
reconectar con `Last-Event-ID`, el stream avisa con `resync` si el reenvío puede tener huecos, así
que el cliente solo recarga su estado entonces. Sin ese campo, recarga en cada reconexión.

## Rutas

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /v1/me` | — | `{id, name, role, department, tokenExpiresAt}` |
| `GET /v1/me/preferences` · `PUT` `{locale?, autonomy?, style?}` | | preferencias del empleado (`style`: `concise` o `detailed`) |
| `GET /v1/memory` | — | memoria del empleado y decisiones del departamento `[{id, goalId, title, scope, mine, chunks, createdAt}]` |
| `POST /v1/goals/{id}/remember` | `{scope}` (`me` o `department`) | `{id, scope, chunks}`; `department` exige permiso de escritura en la base (403) |
| `DELETE /v1/memory/{id}` | — | `{ok}` (la propia, o una decisión del departamento si eres admin) |
| `GET /v1/chat-models` | — | modelos del modo chat por rol `[{id, name, purpose, model, selectable, available}]` (`id`: `plan`, `work`, `code`, `vision`, `guard`, `embed`; `guard` y `embed` no se eligen: trabajan siempre; `available` aplica la política del departamento y `MAD_CODE_ENABLED`) |
| `GET /v1/agents` | — | `[{id, description, color, purpose, tools, plannable, available, capabilities?, risk?, permissions?, inputs?, outputs?, guardOutput?, approval?}]` |
| `POST /v1/goals` | `{text, attachments:[{name, text} o {name, data, mimeType?}] (≤5), autonomy?: "advisor"\|"assistant"\|"autonomous", locale?: "es"\|"en", repo?}` (`repo`: uno de `GET /v1/repos`, para tareas de código; `followUp`: id de un objetivo propio que este continúa; `mode`: `"documents"` (por defecto: plan de agentes sobre la base, citado y verificado) o `"chat"` (conversación general con herramientas y acciones en el PC del empleado por medio de su cliente); `clientTools` (solo chat, ≤80): `[{name, description, parameters, access: "read"|"write", critical?}]`, las integraciones (`int_*`) y herramientas MCP (`mcp_*`) que el cliente ejecuta por el empleado; solo `int_*` con `access: "read"` corre sin preguntar; `chatModel` (solo chat): `"auto"` (por defecto) o un rol de `GET /v1/chat-models` (`plan`, `work`, `code`, `vision`), estricto y sin respaldo; 409 si el rol no está configurado o el departamento lo apagó, y las imágenes adjuntas piden `vision`; `localProject` (solo chat, sin `repo`): `{id, path, name, git?, branch?, commit?, dirty?}`, una carpeta del PC del empleado que su cliente abrió (`id`: 32 hex del cliente); MAD nunca la lee: trabaja con las herramientas `pc_*` del cliente, que lleva el `projectId` en cada `clientCall`, y no ofrece `code_task`; sin `locale` o `autonomy` se usan las preferencias) | `{id}`; con la cabecera `Idempotency-Key`, repetir la petición devuelve el mismo objetivo |
| `GET /v1/goals` | — | resúmenes `[{id, title, state, autonomy, createdAt, updatedAt, spentUsd, budgetUsd, tasks, done, failed, error, pauseReason}]` |
| `GET /v1/goals/{id}` | — | objetivo completo: plan (`planHash`), tareas con log, `risk` y `requiresApproval`, evidencia con `trust`, respuesta, verificación, artefactos, uso, `estimatedTokens`, `estimatedUsd`, `pauseReason` |
| `POST /v1/goals/{id}/execute` | — | ejecuta un plan propuesto (nivel *advisor*) |
| `POST /v1/goals/{id}/cancel` | — | `{ok}` |
| `DELETE /v1/goals/{id}` | — | `{ok}` (borra contenido y artefactos; la auditoría queda) |
| `POST /v1/goals/{id}/tasks/{task}/cancel` · `/retry` | — | `{ok}` |
| `GET /v1/goals/{id}/audit` | — | cadena `[{scope, seq, at, kind, actor, model, taskId, employeeId, departmentId, detail, prevHash, hash}]` |
| `GET /v1/goals/{id}/audit/verify` | — | `{ok, entries, brokenAt, head?}` |
| `GET /v1/goals/{id}/artifacts/{artifact}` | — | `{text}`; para imágenes y videos `{text: "", mimeType, size, contentUrl}` |
| `GET /v1/goals/{id}/artifacts/{artifact}/content` | — | el archivo (`image/jpeg`, `video/mp4`, …) |
| `GET /v1/media` | — | galería del empleado: imágenes y videos de sus objetivos `[{goalId, goalTitle, id, name, kind, mimeType, size, meta, createdAt}]` |
| `GET /v1/pending` | — | `{approvals:[…], questions:[…], clientCalls:[…]}` (solo las que siguen vigentes) |
| `POST /v1/client-calls/{id}/result` | `{ok, denied, output}` (≤60 000 caracteres) | `{ok}`: el cliente (MADI) ejecutó, falló o el empleado denegó una acción en su PC del modo chat; una vez, solo su dueño |
| `POST /v1/questions/{id}/reply` | `{text}` | `{ok}` |
| `POST /v1/approvals/{id}` | `{allow: bool, actionHash?}` | `{ok}` |
| `GET /v1/kb` | — | colección del departamento (`canWrite`) |
| `GET /v1/kb/documents` | — | `[{id, name, chunks, updatedAt, uploadedBy, trust, sha256, canDelete}]` |
| `POST /v1/kb/documents` | `{name, text}` o `{name, data, mimeType?}` (PDF o DOCX en base64; se indexa su texto) | `{id, chunks, sha256, trust}`; 403 sin permiso, 422 si el guard lo bloquea |
| `DELETE /v1/kb/documents/{doc}` | — | `{ok}`; solo quien lo subió o un admin (403) |
| `GET /v1/kb/audit` | — | cadena de auditoría de la base del departamento |
| `POST /v1/kb/search` | `{query, k?}` | fragmentos `[{chunk:{source, startLine, endLine, heading, text}, score, docId, trust, …}]` |
| `GET /v1/tokens` · `POST` `{name, scopes, ttlDays?}` · `DELETE /{id}` | | tokens `mcp_` del empleado para el servidor MCP (el token se muestra una vez); `GET` también lista los `scopes` |
| `POST /mcp/` | MCP (Streamable HTTP) | servidor MCP de MAD (abajo); `Authorization: Bearer mcp_…` o el token del empleado |
| `GET /.well-known/agent-card.json` | — | Agent Card A2A v1.0 (pública) |
| `POST /a2a` | JSON-RPC 2.0 (A2A v1.0) | `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask`, `SubscribeToTask`; mismo token que `/mcp` |
| `GET /v1/remote-agents` | — | agentes A2A externos del departamento `[{name, available, description, skills, class, error}]` |
| `GET` · `PUT /v1/admin/policy` | `{maxAutonomy?, disabledAgents?, dailyTokenBudget?, dailyUsdBudget?, employeeDailyTokenBudget?, kbWriteRole?}` | política del departamento (solo admins; solo restringe) |
| `GET` · `POST /v1/admin/employees` | `{name, email?, role?}` | empleados del departamento; al crear devuelve el token una vez |
| `POST /v1/admin/employees/{id}/rotate` · `/revoke` · `/activate` · `PUT …/role` | | gestión de empleados del propio departamento (nunca a uno mismo, salvo rotar) |
| `GET /v1/admin/usage` · `GET /v1/admin/audit?scope=admin\|kb` | — | uso del día y cadenas de auditoría del departamento |
| `GET /v1/repos` | — | repositorios del departamento para el agente `code`: `[{name, branch, commands, testCommand, verify, push, claudeCode, cloudCode}]` (`cloudCode`: el operador permite el modelo de código en la nube en ese repo) |
| `POST /v1/repos/import` | `{name, branch, commit?: SHA, files:[{path, content}]}` | `{repo, branch, commit, files}`: copia inmutable de texto elegida desde MADI, registrada para el departamento. Requiere código y `MAD_PROJECTS_ROOT`; máximo 3000 archivos, 1 millón de caracteres por archivo, 8 MB totales. Rechaza rutas privadas, Git interno y recorridos fuera del proyecto. Sin comandos ejecutables ni push. No cambia la carpeta local. |
| `GET /v1/architectures` | — | plantillas para proyectos nuevos `[{id, name, description, stack, custom, commands}]` (`custom`: la arquitectura la escribe el empleado); `[]` sin `MAD_PROJECTS_ROOT` |
| `POST /v1/projects` | `{name, architecture, customArchitecture?}` | `{repo, branch, architecture, commands}`: crea la carpeta en `MAD_PROJECTS_ROOT` con la plantilla, `ARCHITECTURE.md` y git en `main`, y la registra como repositorio del departamento; 409 sin `MAD_PROJECTS_ROOT`, 422 nombre inválido o repetido o bloqueado por el Safety Guard |
| `GET /v1/mcp` | — | servidores MCP que puede usar el departamento: `[{name, transport, status, error, tools:[{name, qualified, description, class, inputSchema}]}]` |
| `POST /v1/mcp/refresh` | — | `{ok}`; reconecta los servidores MCP (solo admins, 403) |
| `GET /v1/events[?goal=<id>][&after=<id>]` | — | SSE (abajo) |
| `GET /metrics` | — | Prometheus; requiere `Authorization: Bearer <MAD_METRICS_TOKEN>` |

Tiempos en milisegundos Unix. JSON en camelCase.

## Archivos (fase 11.4)

- **Adjuntos** (`attachments[].data`, base64, máx. 20 MB):
  - PDF (con capa de texto), DOCX y texto se convierten en texto;
  - PNG, JPEG y WebP (máx. 4 MB) quedan como imágenes del objetivo para el agente `vision`.
  - El tipo lo decide el contenido, no el nombre ni el `mimeType`. Los PDF escaneados (sin texto)
    se rechazan por ahora.
- **Artefactos**: `kind` puede ser `image` o `video`, con `mimeType` y `meta` (`prompt`, `seed`,
  `model`, `source`). Su contenido se descarga en `…/content`.

## Eventos (SSE `GET /v1/events`)

### Formato y reenvío

- Cada evento llega como `id: <n>` + `data: {"type": …}`, y solo llegan los eventos del empleado.
- Los ids crecen, aunque no siempre de uno en uno, también entre reinicios de MAD (enteros grandes;
  trátalos como opacos).
- Cada 15 s llega un comentario `: keepalive`. Si pasan unos 45 s sin bytes, el cliente reconecta
  con `Last-Event-ID: <último id>` (o `?after=<id>`) y recibe lo que se perdió.
- MAD guarda los últimos `MAD_EVENT_REPLAY` eventos por empleado (en NATS, según la retención del
  stream). Si al reconectar no puede garantizar que el reenvío esté completo (MAD se reinició, o se
  descartaron eventos del hueco), el stream empieza con `{"type": "resync"}` (sin `id`): el cliente
  vuelve a pedir `/v1/goals` y `/v1/pending` en vez de fiarse del reenvío. Desde 2026-10-11.

### Tipos

| `type` | Campos |
|---|---|
| `goal` | `goal` (resumen, con `pauseReason`) |
| `plan` | `goalId, summary, tasks` (cada tarea con `risk`, `requiresApproval`, `timeoutS`) |
| `task` | `goalId, task` (sin log) |
| `log` | `goalId, taskId, line:{at, kind, text}` |
| `cost` | `goalId, spentUsd, budgetUsd, daySpentUsd, dayBudgetUsd, usage` |
| `evidence` | `goalId, items:[{id:"S1", source, startLine, endLine, heading, excerpt, taskId, docId, trust, …}]` |
| `artifact` | `goalId, artifact:{id, name, kind, …}` |
| `answerDelta` | `goalId, text` (respuesta en streaming) |
| `done` | `goalId, state, answer, verification, error` |
| `approval` / `approvalClosed` | `approval` (abajo) / `id` |
| `question` / `questionClosed` | `question:{id, goalId, taskId, text, createdAt, expiresAt}` / `id` |
| `clientCall` / `clientCallClosed` | `call:{id, goalId, taskId, tool, args, confirm, risk, action, actionClass, createdAt, expiresAt}` / `id`. Modo chat: una acción en el PC del empleado (`pc_list`, `pc_read`, `pc_search`, `pc_open`, `pc_write`, `pc_mkdir`, `pc_move`, `pc_delete`, `pc_run`) o una de sus `clientTools` (`int_*`, `mcp_*`) que el cliente ejecuta y contesta con `POST /v1/client-calls/{id}/result`. `confirm`: el Policy Engine pide confirmación (todo lo que no es lectura). Sin respuesta en 10 min cuenta como "no hecho" |
| `testResult` | `goalId, taskId, result:{phase, command, at, passed, framework, total, failed, errors, skipped, failures, summary}` (agente `code` con repositorio) |
| `goalDeleted` | `goalId` |
| `resync` | (nada) primer evento de una reconexión cuyo reenvío puede tener huecos: recargar el estado |

### Tarjetas de aprobación

Todas las aprobaciones traen estos campos:

```text
id, goalId, taskId, createdAt, expiresAt, kind, risk, actionHash, action, actor, actionClass
```

Según `kind` traen además:

- **`tokens`** (presupuesto):
  - `scope`: `"goal"`, `"daily"` o `"estimate"`.
  - `unit`: `"tokens"` o `"usd"`.
  - `spentTokens`, `budgetTokens`, `proposedTokens`, `spentUsd`, `budgetUsd`, `proposedUsd`,
    `daily`.
- **`task`** (tarea de riesgo alto): `taskTitle`, `agent`, `impact`.
- **`tool`** (llamada del agente `mcp` a una herramienta que no es de solo lectura): `server`,
  `tool`, `toolDescription`, `arguments` (JSON de los argumentos, recortado). La aprobación vale
  solo para esos argumentos exactos.
- **`remote`** (mensaje del agente `remote` a un agente A2A externo que no es `READ`): `agent`,
  `message`. Vale solo para ese mensaje exacto.
- **`delegate`** (enviar una tarea de código a Claude Code): `repo`, `branch`, `provider`,
  `taskTitle`. Crítica.
- **`cloudCode`** (2026-10-14: el agente `code` trabaja la tarea con el modelo en la nube, p. ej. NVIDIA,
  porque no hay modelo propio; el código sale de la organización): `repo`, `branch`, `provider`,
  `taskTitle`. Crítica, en cada tarea. Denegarla o dejarla caducar falla la tarea sin enviar nada.
- **`apply`** (aplicar el diff del agente `code` a su rama): `repo`, `branch`, `files`, `insertions`,
  `deletions`, `diffArtifactId`, `tests`. Riesgo alto.
- **`push`** (subir esa rama al remoto; solo si el operador lo habilitó): `repo`, `branch`,
  `commit`. Riesgo crítico, se pide en cualquier nivel de autonomía.

Las tareas del agente `code` con repositorio traen `tests` (cada corrida de pruebas) y `diff`
(`{artifactId, branch, files, insertions, deletions, sha256, truncated, commit, pushed}`). Si las
pruebas siguen fallando tras los intentos permitidos, la tarea falla con un error que empieza por
`FAILED_AUTOFIX_LIMIT` y el diff queda como artefacto para revisión.

En `mode: "chat"`, el asistente también puede llamar a `code_task` para programar, explicar o
corregir código con el agente `code`. Usa el `repo` elegido al crear el objetivo; el modelo no
puede cambiarlo. Sin repositorio genera código como artefacto. Con repositorio usa el mismo
flujo de pruebas, diff y aprobaciones `apply`/`push`; el cliente puede mostrar estas tarjetas
dentro del chat. Se mantienen las políticas del departamento, presupuesto y Safety Guard.

El chat detecta formas comunes de pedir permiso por texto («dime sí y creo el archivo») y
reintenta una vez para preparar la llamada que abre la tarjeta de confirmación. El borrador
no se convierte en autorización ni se ejecuta como código. Si ya se intentó una acción, la
corrección solo resume su resultado, sin herramientas. Si falta el repositorio o un dato,
se solicita ese dato. El texto final se publica después de esta revisión y del Safety Guard;
los eventos de progreso y las tarjetas siguen llegando mientras se ejecutan las herramientas.

Antes de publicar la respuesta del chat, un revisor contrasta las afirmaciones de lectura,
escritura y pruebas con los resultados durables de las llamadas del cliente y los diffs/commits
de las tareas de código. Las respuestas anteriores del asistente no sirven como comprobante.
Una respuesta sin respaldo se corrige una vez; si no puede verificarse, se muestra el estado
real de ejecución. Guardar un commit en `mad/<goal>/<task>` no modifica la carpeta local del
usuario ni integra la rama. La respuesta y la tarjeta de aprobación explican ese destino.

`pc_edit` reemplaza una coincidencia exacta y única en un documento UTF-8 (hasta 1 MB), conserva
el resto del archivo y rechaza el cambio si el contenido varió durante la aprobación. MADI
verifica `pc_write` y `pc_edit` leyendo de nuevo los bytes escritos. `pc_read` devuelve el rango
real leído y el próximo `offset` dentro del límite de respuesta; no omite líneas al paginar.

Una aprobación es de un solo uso y caduca en `expiresAt`. Caducada, cuenta como **denegada**. Si
el cliente envía `actionHash`, MAD solo la aplica cuando coincide con el de la acción.

## Servidor MCP (`/mcp/`)

MAD también es un servidor MCP (Streamable HTTP, sin estado, JSON). Cada herramienta actúa como
el empleado dueño del token, con la misma política, aprobaciones, presupuesto y auditoría.

| Herramienta | Scope | Qué hace |
|---|---|---|
| `mad.plan` | `mad:plan` | propone un plan (nivel *advisor*) y devuelve el objetivo |
| `mad.execute` | `mad:execute` | ejecuta un plan propuesto (`wait_s` para esperar) |
| `mad.research` | `mad:execute` | pregunta con respuesta citada y verificada |
| `mad.code` | `mad:execute` | objetivo de código sobre un repositorio (el diff espera aprobación) |
| `mad.status` · `mad.artifacts` · `mad.pending` | `mad:read` | estado, artefactos, aprobaciones abiertas |
| `mad.cancel` | `mad:cancel` | cancela un objetivo |
| `mad.approve` | `mad:approve` | decide una aprobación; exige `allow` y `action_hash` |

Claude Code:

```powershell
claude mcp add --transport http mad https://<mad>/mcp/ --header "Authorization: Bearer mcp_…"
# o con el puente stdio (token en la variable, nunca en la línea de comandos):
$env:MAD_MCP_TOKEN = "mcp_…"; claude mcp add mad -- uv run --directory <mad>\server python -m mad_api.mcp_server --url https://<mad>
```

## Reglas para clientes

- **Datos, no instrucciones**: respuestas, fragmentos, logs y artefactos se muestran como texto
  plano (Markdown sin HTML). Nunca se ejecutan.
- **Aprobaciones fail-safe**: si el usuario no responde, el cliente no responde; la aprobación
  caduca y cuenta como "no". Nunca se aprueba por defecto. Muestra el riesgo, la acción y la
  caducidad, y envía `actionHash`.
- **Kinds desconocidos**: si llega una aprobación de un `kind` que el cliente no sabe mostrar,
  la muestra genérica (acción, riesgo, actor). Nunca la aprueba sola.
- **Independencia**: si MAD no responde, el cliente sigue funcionando sin él y lo muestra como
  desconectado.

## Equipos aprobados y capacidades (2026-10-18, aditivo a /v1)

Todas estas rutas requieren Bearer y aplican el límite de peticiones del empleado:

| Método | Ruta | Respuesta |
|---|---|---|
| GET | `/v1/capabilities` | `{schemaVersion: 1, generatedAt, capabilities: [...]}` |
| GET | `/v1/agent-templates` | Catálogo acotado de plantillas, versión, agente base, herramientas y disponibilidad |
| GET | `/v1/goals/{id}/agent-instances` | Instancias del objetivo propio; 404 para otros empleados |

Una capacidad contiene `id`, `implemented`, `configured`, `authorized`, `available`, `health`
y `checkedAt`. `available` significa configurada y permitida por departamento; no garantiza salud,
presupuesto o aprobación de una acción. En esta versión `health` es `unknown` y `checkedAt` es null.
El catálogo no hace llamadas de pago ni expone URLs, claves o rutas de infraestructura.

`POST /v1/goals` acepta `team` opcional: lista de `{id, templateId, title, instructions?,
dependsOn?, timeoutS?}`. Los campos de cada miembro son estrictos; no se aceptan herramientas,
modelos, scopes, identidades o permisos personalizados. Requiere `MAD_AGENT_FACTORY_ENABLED=true`
y modo `documents`; el repositorio es el `repo` autorizado del objetivo. Sin `team` ni `teamMode: "auto"` se conserva
el planificador habitual. El equipo admite un solo escritor de repositorio. Los rechazos de
validación son 422; no crean objetivos parciales.

Las tareas añaden `templateId` y `templateVersion` (null en tareas anteriores). Las instancias
tienen ID estable `goalId:taskId` y exponen estado, dependencias, intentos, errores, pruebas, diff
y costo. La revisión independiente de código queda en `diff.review`; el commit se vincula al
hash revisado y `diff.baseCommit`. No equivale a una certificación de seguridad del código.

En modo documentos, `answerDelta` se emite después del guard y las correcciones, con el texto
final acumulado. El consumidor no debe asumir un número de fragmentos. `done` sigue siendo el
estado del proceso; consultar tareas y `verification` para conocer fallos o afirmaciones pendientes.

Alcance, ejemplo, límites y reversión: [roadmap MAD/MADI 2.0](roadmap-mad-madi-2.md).

## Selección automática y evidencias (2026-10-19, pendiente de validación funcional)

`GET /v1/info` anuncia los contratos aditivos mediante
`contracts: {capabilities: 1, agentTeams: 1, executionEvidence: 1}`. Es información de
compatibilidad, no permiso de uso. MADI consulta después el inventario autenticado y las
plantillas. Si el contrato falta o tiene otra versión, conserva el flujo anterior.

`POST /v1/goals` acepta `teamMode: "auto"` para seleccionar el equipo con el planificador
existente. Requiere el flag de fábrica y modo documentos; no admite simultáneamente un
`team` explícito ni un `localProject`. El resultado es JSON estricto y pasa el mismo compilador
de plantillas/DAG que los equipos explícitos. Hay como máximo un intento de reparación,
comprobando presupuesto antes de cada llamada. El equipo seleccionado se persiste antes
de instanciar tareas y se reutiliza al reanudar. No se amplían permisos ni se autoriza apply.
La aceptación HTTP devuelve el objetivo; una selección fallida termina ese objetivo como
`failed` con su error, sin ejecutar especialistas.

| Método | Ruta | Respuesta |
|---|---|---|
| GET | `/v1/goals/{id}/execution-evidence?offset=0&limit=50` | `EvidencePage`, versión 1; limit 1–100 |
| GET | `/v1/goals/{id}/tasks/{taskId}/logs` | Últimas líneas conservadas de la tarea (máximo 200) |

Ambas rutas exigen el propietario del objetivo y el límite de peticiones habitual. Un objetivo
ajeno o una tarea inexistente devuelve 404. La página incluye `goalId`, `total`, `offset`,
`nextOffset`, `approvalsTruncated` e `items`. Cada `ExecutionEvidence` contiene:

- Identidad `goalId:taskId`, agente, plantilla/versión, estado, intentos, entorno y timestamp.
- Referencias a artefactos y logs, hash del diff, commit, revisión independiente y
  `changeStatus: none | proposed | committed | pushed`.
- `testSummary`: historial registrado y conteos de la última comprobación de cada comando
  del controlador desde el inicio de la ejecución actual. Los comandos pedidos por el
  agente permanecen en el historial, pero no certifican la verificación del controlador.
- `approvals`: ID de aprobación, hash de acción, clase de tarjeta, estado y fechas. Se
  consultan hasta 500 recibos recientes del objetivo; si hay más, se señala truncamiento.
  Los recibos de presupuesto a nivel objetivo no se atribuyen artificialmente a una tarea.
- Costo USD, uso de tokens, error y `verification: unverified | checksPassed | checksFailed`.
  `checksPassed` requiere tarea terminada y comprobaciones del controlador registradas.
  No demuestra cobertura completa, calidad general ni aplicación del diff.
- `snapshotSha256`: SHA-256 del JSON con claves ordenadas, sin espacios, UTF-8 y sin el propio
  campo de hash. Identifica el contenido de la instantánea; no es firma ni reemplaza la cadena
  de auditoría. El endpoint devuelve el estado actual, no una colección inmutable de versiones.

El entorno es `mad-runner`, `mad-process` o `unknown`; se registra al invocar el ejecutor.
Un runner HTTP no demuestra por sí mismo aislamiento Docker. Los errores del runner se
guardan como comprobaciones fallidas antes de emitir el evento. No se inventan recibos
para llamadas de PC, proveedores o despliegues sin un contrato de ejecución específico.

MADI muestra equipo automático, catálogo y evidencias; usa los endpoints ya existentes de
cancelación/reintento por tarea. La vista de evidencias muestra la primera página y avisa
si hay más registros o aprobaciones truncadas. Sus textos de interfaz están en español e inglés.
La recaptura HTTP/SSE y las pruebas automatizadas/manuales de este incremento están pospuestas
por indicación del usuario; el fixture conservado corresponde al incremento anterior.

## Salud y límites de instancia (2026-10-19, pendiente de validación funcional)

- `GET /healthz` mantiene la señal de proceso vivo, sin consultas a dependencias.
- `GET /readyz` devuelve solo `{status}`: HTTP 503 para `notReady`, 200 para `ready` o
  `degraded`. No requiere token ni revela componentes o direcciones; sirve incluso cuando
  la base de datos impide autenticar al empleado.
- `GET /v1/readiness` requiere el Bearer del empleado y devuelve `schemaVersion: 1`,
  `status`, `checkedAt`, `validUntil` y `checks: [{id, required, status, checkedAt}]`.
  `/v1/info.contracts.readiness: 1` permite descubrir el contrato desde MADI.

Ambas consultas de readiness comparten comprobaciones y caché de 30 segundos por proceso.
Cada grupo de consultas está acotado a seis segundos; el chequeo posterior del runner tiene
su propio límite. La base de datos se consulta con `SELECT 1`, Qdrant con existencia de la
colección y los modelos con su catálogo `/models`; no hay inferencia ni comandos de prueba.
NATS refleja el estado de conexión del cliente, sin publicar mensajes. El runner HTTP usa
`/healthz`. El runner local, las integraciones y multimedia sin sonda segura quedan `unknown`;
la ausencia de configuración se representa como `notConfigured`.

Base de datos, conocimiento, planificador, guard y eventos son requeridos; embeddings también
cuando la búsqueda semántica está activa. Fallos de dependencias requeridas producen `notReady`;
fallos o salud desconocida en opcionales configurados producen `degraded`. La comprobación es
del proceso y sus dependencias: no certifica migraciones SQL, escrituras, worker remoto disponible,
autorización departamental, autenticación del runner ni ejecución de un objetivo completo.
MADI muestra la fecha de observación y marca los datos caducados; no bloquea funciones locales.

Las instancias de plantillas añaden `instanceCreatedAt`, `expiresAt`, `tokenBudget` y `budgetUsd`.
Sus valores se guardan en el JSON de tarea; evidencias e instancias exponen caducidad y límites.
Los límites los fija el operador, sin campos de solicitud que permitan elevarlos:

| Variable | Predeterminado | Alcance |
|---|---|---|
| `MAD_TEAM_TASK_TTL_S` | 86400 | Vida de la instancia, incluidas colas y aprobaciones |
| `MAD_TEAM_TASK_TOKEN_BUDGET` | 80000 | Tokens acumulados registrados por instancia |
| `MAD_TEAM_TASK_USD_BUDGET` | 0 | Costo acumulado; 0 desactiva únicamente este tope monetario |

La creación del equipo fija el inicio de vida. Instancias antiguas sin fecha propia usan la
fecha del objetivo al inicializar los límites. Reintentar o reiniciar no restablece uso ni
caducidad. Reducir límites del operador restringe instancias existentes en sus puntos de
control; aumentarlos no amplía una asignación ya fijada. Un reintento agotado se rechaza con 409.

En el ejecutor principal `ToolLoopRunner`, cada ronda contabiliza consumo antes de ejecutar
herramientas. Se comprueba presupuesto antes de nuevas rondas/herramientas y en las puertas
de aprobación y aplicación. El revisor independiente comparte el presupuesto de la tarea
de código. Los adaptadores alternativos conservan contabilidad al retornar, no por ronda.
La delegación externa y multimedia registran el costo que reportan al finalizar su llamada.

El tope se aplica sobre consumo reportado: una llamada ya iniciada puede rebasarlo; no es
una reserva exacta de tokens o dinero. Una llamada cancelada sin recibo puede haber generado
costo en el proveedor que MAD todavía desconoce. La caducidad cancela la tarea activa y
cierra sus pendientes, pero no garantiza detener trabajo remoto que ignore cancelación.
Tareas en cola o planes propuestos se rechazan al intentar ejecutarse si ya caducaron.
Los errores `INSTANCE_EXPIRED`, `INSTANCE_TOKEN_BUDGET` e `INSTANCE_USD_BUDGET` se registran
sin reintento automático. Las tareas anteriores sin plantilla conservan sus límites de objetivo.
