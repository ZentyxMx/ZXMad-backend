# MAD API v1 — contrato para clientes (MADI u otros)

Actualización 2026-10-20, equipos manuales: `contracts.manualTeams: 1` anuncia
`GET /v1/team-options?repo=...` con autenticación de empleado. Sin `repo` evalúa el contexto
sin repositorio; un repo fuera del departamento da 404. Respuesta:

- `schemaVersion: 1`, `repo` nullable, `enabled` (fábrica), `maxMembers` (mínimo de los límites
  de tareas/profundidad) y `writerHandoff`.
- `templates`: catálogo con `repositoryWriter` y disponibilidad en ese repositorio.
- `skills`: objeto de catálogo (`schemaVersion`, `skills`) con las mismas referencias y
  procedencia que `/v1/skills`, incluyendo adaptaciones ECC deshabilitadas o disponibles
  según la configuración. Es información para seleccionar, no una concesión de permisos.

MADI envía el equipo manual mediante `POST /v1/goals` con `team` existente, omitiendo workflow
y manteniendo `teamMode` manual. Cada miembro lleva `id`, `templateId`, `title`, `instructions`,
`dependsOn` y hasta tres `skills: [{id, version, sha256}]`. El editor genera una secuencia;
el servidor conserva la validación del DAG y las políticas existentes. La UI no sustituye
una referencia por otra versión tras refrescar el catálogo: requiere nueva elección.
El fixture HTTP incluye el catálogo sin repositorio y la respuesta de execution-evidence para
un objetivo anterior al workflow; no sustituye casos de equipo habilitado ni un objetivo real.

Actualización 2026-10-20, Project Architect: `contracts.projectArchitect: 1` anuncia
el preset opcional `project-v1` en `POST /v1/goals`, sin equipo manual/automático ni modo chat.
Requiere repositorio autorizado y los flags de fábrica, flujo de programación y Project
Architect habilitados; `GET /v1/repos` informa `projectWorkflowAvailable` por repositorio.
El equipo fijo `design → implementation → assessment` genera primero un blueprint estricto
con requisitos, decisiones, riesgos y rutas exactas de entregables. Preguntas no resueltas
bloquean implementación hasta obtener una respuesta validada; el blueprint no concede
permisos ni autoriza comandos o despliegues.

`GET /v1/goals/{id}/execution-evidence` agrega `project` con el blueprint y, tras el commit
revisado, un manifiesto ligado al commit, árbol, diff y blueprint. El manifiesto verifica
identidad/presencia de los archivos declarados: cada archivo regular y no vacío incluye el blob
ID y tamaño en bytes del árbol Git inmutable. Un mismo path no puede contarse en más de una
categoría de entregables. La huella del snapshot del manifiesto se valida antes de considerar
vigente la entrega. Esto detecta recibos incompletos o alterados, pero no certifica semántica,
calidad ni satisfacción de requisitos.
`deliveryVerified` además requiere checks del árbol final y revisión independiente aprobada.
El campo `project` incluye también `assessment` y `assessmentCurrent` cuando el evaluador QA
termina. La evaluación contiene un resumen y exactamente una afirmación por criterio de
aceptación (`requirementId`, texto exacto, `status`, justificación y referencias `check:` o
`file:`), ligados al blueprint, commit y árbol evaluados. Incluye recibos de los checks citados;
el servidor valida que pertenezcan al intento y árbol registrados, y que una afirmación
`supported` cite un check superado. MADI comprueba cobertura, referencias y vigencia antes de
mostrarla. Es un juicio del agente, no evidencia objetiva, aprobación humana ni garantía de
cobertura o satisfacción real de los requisitos. Un reporte histórico puede seguir visible con
`assessmentCurrent: false`.
La capacidad permanece optativa y no cambia el flujo de objetivos anteriores. La recaptura
incluye el nuevo campo aditivo `project` (null para un objetivo anterior al workflow); todavía
no hay una captura de un objetivo `project-v1` completado. Las pruebas funcionales/manuales
siguen pendientes.

Actualización 2026-10-19, flujo de programación: `contracts.codingWorkflow: 1` anuncia
el preset optativo `coding-v1`. Ejemplo de cuerpo de `POST /v1/goals`:

```json
{"text":"Implementa el cambio solicitado","repo":"mi-repo","workflow":"coding-v1","autonomy":"advisor"}
```

`workflow` es nullable y solo acepta ese identificador; no se combina con `team` no vacío,
`teamMode: auto`, modo chat ni proyecto local. El servidor exige fábrica y
`MAD_CODING_WORKFLOW_ENABLED`, repositorio autorizado con testCommand y plantillas/modelos
disponibles. `advisor` conserva la revisión del plan antes de ejecutar. No se cambia el flujo
por defecto de los objetivos que omiten `workflow`.

`GET /v1/capabilities` añade `codingWorkflow`; `GET /v1/repos` añade
`codingWorkflowAvailable` por repositorio. Son configuración/disponibilidad, no sondas de salud
ni aprobación de apply/push/nube. El servidor vuelve a validar al recibir y ejecutar el objetivo.

El objetivo y la página de execution-evidence incluyen `workflow`. Las tareas y cada evidencia
incluyen `workflowSteps` (vacío fuera del flujo): etapas `initialChecks`, `implementation`,
`review`, `verification`, `apply`; estados `running`, `completed`, `failed`, `skipped`; `at`
en milisegundos y `reused` para evidencia conservada de un intento anterior.
Completado describe la etapa: una comprobación inicial completada puede haber registrado
tests fallidos. Los resultados siguen en `tests`/`testSummary.records`, con fases
`workflow baseline` y `workflow verification`; solo esta última participa en la verificación
actual de comandos. Etapas omitidas no equivalen a cambios aplicados. El estado de aprendizaje
permanece en `learning` y no promete que se haya guardado memoria.

Actualización 2026-10-19, aprendizaje con evidencia: `/v1/info.contracts.verifiedLearning: 1`
anuncia el campo aditivo `learning` en `GET /v1/goals/{id}/execution-evidence`. Su evaluación
abarca el objetivo completo, incluso cuando `items` está paginado. Incluye `schemaVersion: 1`,
`eligible`, `reasons`, `answerSha256` (nullable), `goalSha256`, `evidenceRefs`, `codeTaskIds`
y `snapshotSha256`. Los motivos son `goalIncomplete`, `answerUnverified`, `tasksIncomplete`,
`sourcesUnverified` y `codeUnverified`; elegible significa lista vacía, no que la memoria
se haya guardado. Los hashes identifican contenido histórico, no certifican corrección.
Clientes anteriores pueden ignorar el campo; los nuevos no infieren éxito si falta.

Los objetivos añaden `verificationAnswerSha256`, que liga el veredicto a la respuesta exacta.
Las comprobaciones de código de equipos añaden `repositoryTree` (nullable), y el diff
registra `requiredChecks` y `tree`. La memoria automática exige tareas completas, respuesta
verificada y fuentes diferentes de otros recuerdos; el código exige checks del árbol final,
revisión independiente y commit. Guardar manualmente conserva su significado de decisión
del usuario, incluso sin elegibilidad automática.

`GET /v1/memory` añade `kind: manual | verified | legacy` y `revoked`. Un recuerdo revocado
puede permanecer listado si falló su eliminación física; se excluye de búsquedas y se puede
reintentar DELETE. Las búsquedas también excluyen objetivos borrados, incompletos o cuya
huella cambió. Se requiere la migración nueva `0007_memory_provenance`; su validación y la
recaptura de contratos siguen pospuestas al último bloque por instrucción del usuario.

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

Los contratos opcionales se negocian únicamente con `api: 1` y versiones numéricas exactas
en `contracts`. Un servidor v1 anterior sin `contracts` conserva objetivos, aprobaciones y
controles de tareas; una extensión ausente, malformada o de versión desconocida queda
deshabilitada. Campos y nombres de contratos desconocidos se ignoran. El anuncio no habilita
flags, permisos ni proveedores.

| Contrato, versión actual 1 | Dependencias de compatibilidad |
|---|---|
| `capabilities` | API v1 |
| `agentTeams` | `capabilities` |
| `agentSkills` | API v1 |
| `eccSkills` | `agentSkills` |
| `executionEvidence` | API v1 |
| `verifiedLearning` | `executionEvidence` |
| `codingWorkflow` | `agentTeams` y sus dependencias |
| `projectArchitect` | `codingWorkflow` y sus dependencias |
| `manualTeams` | `agentTeams` y sus dependencias; enviar skills exige además `agentSkills` |
| `readiness` | API v1 |

MADI aplica esta negociación en el modelo de presentación y en las operaciones opcionales
del cliente Rust. El cliente nativo comparte la consulta entre lecturas durante como máximo
30 segundos por conexión; los envíos de equipos y workflows vuelven a consultar `/v1/info`
antes del POST. Si falta el contrato, el envío se rechaza; no se transforma en un objetivo
genérico. Cambiar URL, token o configuración invalida el uso de respuestas de la conexión
anterior. Esto no cancela una operación que el servidor ya haya recibido.

La carga de plantillas falla independientemente de capacidades, evidencias, salud y skills.
El canal SSE exige `text/event-stream` y transmite también `testResult`, consumido por la
vista de tareas y la actualización de evidencias.

La herramienta `tests.capture_fixture` está preparada para capturar `/v1/info`, contratos
opcionales negociados, IDs de eventos y todas las páginas de evidencia. Rechaza errores
HTTP, huecos `resync`, finalización incompleta y evidencia truncada; reemplaza el archivo
solo al completar la captura. La nueva captura, sincronización MAD/MADI y matriz de
compatibilidad quedan diferidas al bloque final de validación solicitado por el usuario.

## Rutas

| Método y ruta | Cuerpo | Respuesta |
|---|---|---|
| `GET /v1/me` | — | `{id, name, role, department, tokenExpiresAt}` |
| `GET /v1/me/preferences` · `PUT` `{locale?, autonomy?, style?}` | | preferencias del empleado (`style`: `concise` o `detailed`) |
| `GET /v1/memory` | — | memoria del empleado y decisiones del departamento `[{id, goalId, title, scope, mine, chunks, createdAt, kind, revoked, project, expiresAt}]`. `project`: `repo:<nombre>`, `local:<id>` o `null`; `expiresAt`: cuándo deja de recordarse (`null` = nunca, según `MAD_MEMORY_TTL_DAYS`). Al recordar, MAD prioriza los recuerdos del mismo proyecto del objetivo (×1.5), relega los de otro proyecto (×0.5) y reduce el peso con la edad (vida media `MAD_MEMORY_HALF_LIFE_DAYS`, por defecto 180 días, nunca por debajo de ¼) |
| `POST /v1/goals/{id}/remember` | `{scope}` (`me` o `department`) | `{id, scope, chunks}`; `department` exige permiso de escritura en la base (403) |
| `DELETE /v1/memory/{id}` | — | `{ok}` (la propia, o una decisión del departamento si eres admin) |
| `GET /v1/chat-models` | — | modelos del modo chat por rol `[{id, name, purpose, model, selectable, available}]` (`id`: `plan`, `work`, `code`, `vision`, `guard`, `embed`; `guard` y `embed` no se eligen: trabajan siempre; `available` aplica la política del departamento y `MAD_CODE_ENABLED`) |
| `GET /v1/models` | — | colas del Model Router (MAD + MADI 3.0): `{enabled, models: {<alias>: {concurrency, queue, capabilities, context, active, queued}}}`; con `MAD_MODEL_REGISTRY_ENABLED=false`, `models` vacío. Sin texto de objetivos ni nombres de empleados |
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
| `GET /v1/goals/{id}/artifacts/{artifact}/thumbnail?size=256` | — | miniatura JPEG (32–512 px en el lado mayor) de un artefacto de imagen; 409 si no es imagen, 422 si la imagen está dañada o supera 50 MP |
| `GET /v1/media?offset=&limit=` | — | galería del empleado: imágenes y videos de sus objetivos, más nuevos primero `[{goalId, goalTitle, id, name, kind, mimeType, size, meta, createdAt}]`. Con `limit` (1–200) devuelve una página desde `offset`; la cabecera `X-Total-Count` da el total. Sin parámetros, la lista completa |
| `GET /v1/pending` | — | `{approvals:[…], questions:[…], clientCalls:[…]}` (solo las que siguen vigentes) |
| `POST /v1/client-calls/{id}/result` | `{ok, denied, output}` (≤60 000 caracteres) | `{ok}`: el cliente (MADI) ejecutó, falló o el empleado denegó una acción en su PC del modo chat; una vez, solo su dueño |
| `POST /v1/questions/{id}/reply` | `{text}` | `{ok}` |
| `POST /v1/approvals/{id}` | `{allow: bool, actionHash}` | `{ok}`; `actionHash` es obligatorio cuando la tarjeta tiene acción; solo decide aprobaciones (una pregunta se contesta en `/v1/questions/{id}/reply`) |
| `GET /v1/kb` | — | colección del departamento (`canWrite`) |
| `GET /v1/kb/documents` | — | `[{id, name, chunks, updatedAt, uploadedBy, trust, sha256, canDelete}]` |
| `POST /v1/kb/documents` | `{name, text}` o `{name, data, mimeType?}` (PDF, DOCX, XLSX, PPTX, CSV o texto en base64; se indexa su texto. Con `MAD_OCR_ENABLED`, también páginas escaneadas y fotos PNG/JPEG/WebP de documentos) | `{id, chunks, sha256, trust}`; 403 sin permiso, 422 si el guard lo bloquea |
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
| `GET /v1/repos` | — | repositorios del departamento para el agente `code`: `[{name, branch, commands, testCommand, verify, push, claudeCode, cloudCode}]` (`cloudCode`: el operador permite el modelo de código en la nube en ese repo). `environments` es configuración declarativa del operador; se consulta con `GET /v1/environments` y no habilita despliegues |
| `GET /v1/repos/{name}/ci?provider=github\|gitlab` | — | pipeline de CI generado a partir de los comandos del repositorio, para que una persona lo revise y lo suba: `{provider, path, content, commands, warnings}`. Incluye `testCommand`, `verify` y los comandos con informe `sarif` (con subida SARIF en GitHub e informes JUnit/Cobertura en GitLab); deja fuera `deploy`/`healthCheck`/`rollback`, que corren con las releases de MAD. Las variables `env` se mapean a secretos/variables con el mismo nombre. No escribe ni ejecuta nada; todos los valores van entre comillas JSON, así que la configuración no puede alterar la estructura del YAML. 404 repositorio ajeno; 422 proveedor desconocido |
| `GET /v1/environments` | — | entornos habilitados en los repositorios del departamento, en orden de promoción: `[{repo, environment: "development"\|"staging"\|"production", approvalRequired, promotesFrom, deployable, rollback, reason}]`. `deployable`: el entorno tiene comando `deploy` y `MAD_DEPLOY_ENABLED` está activo; `reason` explica lo contrario. `approvalRequired` siempre es `true` en production |
| `POST /v1/deployments/plan` | `{repo, environment, commit}` (`commit`: id completo de 40 o 64 hex) | plan sin efectos: `{repo, environment, commit, promotionChain, executable, sideEffects: "none", blockers, steps}`. Resuelve el commit solo en el espejo local, sin `fetch` (`resolveCommit`: `verified` con las ramas que lo contienen; `failed` si no existe o no está en `origin/<branch>`; `unknown` si el repositorio no se sincronizó, que no bloquea porque la release hace `fetch`). Lista comprobaciones (`testCommand` + `verify`), aprobación y comandos `deploy`/`healthCheck`/`rollback` de cada entorno de la cadena. `executable`: `POST /v1/deployments` podría ejecutarlo ahora. 404 repositorio ajeno o desconocido; 409 entorno no habilitado; 422 commit inválido |
| `POST /v1/deployments` | `{repo, environment, commit}`; cabecera opcional `Idempotency-Key` | 202, la release: `{id, kind: "release", repo, commit, environment, state, chain, steps, deployed, rolledBack, error, createdAt, updatedAt}`. Requiere `MAD_DEPLOY_ENABLED`, un comando `deploy` + `healthCheck` en cada entorno de la cadena y comprobaciones en el repositorio (409 si falta algo). Ver *Releases* |
| `GET /v1/deployments` | — | las releases propias, recientes primero (50) |
| `GET /v1/deployments/{id}` | — | una release propia (404 si es de otro empleado) |
| `POST /v1/deployments/{id}/rollback` | cabecera opcional `Idempotency-Key` | 202, una release nueva con `kind: "rollback"` y `rollbackOf`: revierte una release `succeeded` en su entorno destino con el comando `rollback` y luego `healthCheck`, con aprobación cuando el entorno la pide (production siempre). 409 si la release no terminó bien, no hay comando `rollback` o una release posterior cambió ese entorno |
| `POST /v1/deployments/{id}/cancel` | — | se detiene antes del siguiente paso y cierra una aprobación pendiente; un comando en curso no se interrumpe. 409 si ya terminó |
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
  - PDF (con capa de texto, o con OCR si `MAD_OCR_ENABLED`), DOCX, XLSX (una tabla Markdown por hoja, hasta 20 hojas, 2000 filas y 50 columnas), PPTX (texto y notas por diapositiva), CSV y texto se convierten en texto;
  - PNG, JPEG y WebP (máx. 4 MB) quedan como imágenes del objetivo para el agente `vision`.
  - El tipo lo decide el contenido, no el nombre ni el `mimeType`. Los PDF escaneados (sin texto)
    se rechazan salvo con `MAD_OCR_ENABLED`, que los lee con OCR y marca esas páginas.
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
| `evidence` | `goalId, items:[{id:"S1", source, startLine, endLine, heading, excerpt, taskId, docId, trust, retrievedAt, …}]`. `trust: "web"`: extracto de una página web (`source` = URL, `retrievedAt` = cuándo la leyó MAD; `null` en el resto) |
| `artifact` | `goalId, artifact:{id, name, kind, …}` |
| `answerDelta` | `goalId, text` (respuesta en streaming) |
| `done` | `goalId, state, answer, verification, error` `verification`: `{supported, unsupported, contradicted, claims:[{claim, status, sources, note}], summary, conflicts}`. `conflicts` (P5-02): `[{topic, sources (≥2 ids), note}]`, puntos en que los extractos se contradicen entre sí; la primera ronda de corrección pide a la síntesis decirlo explícitamente citando cada lado (`[]` en objetivos anteriores) |
| `approval` / `approvalClosed` | `approval` (abajo) / `id` |
| `question` / `questionClosed` | `question:{id, goalId, taskId, text, createdAt, expiresAt}` / `id` |
| `clientCall` / `clientCallClosed` | `call:{id, goalId, taskId, tool, args, confirm, risk, action, actionClass, createdAt, expiresAt}` / `id`. Modo chat: una acción en el PC del empleado (`pc_info`, `pc_list`, `pc_read`, `pc_search`, `pc_open`, `pc_write`, `pc_edit`, `pc_mkdir`, `pc_move`, `pc_delete`, `pc_run`; los clientes fuera de Windows no ofrecen `pc_run` ni `pc_delete` y rechazan abrir programas por nombre) o una de sus `clientTools` (`int_*`, `mcp_*`) que el cliente ejecuta y contesta con `POST /v1/client-calls/{id}/result`. `confirm`: el Policy Engine pide confirmación (todo lo que no es lectura; `pc_open` es un efecto externo, porque una dirección web puede sacar datos del PC). Sin respuesta en 10 min cuenta como "no hecho" |
| `testResult` | `goalId, taskId, result:{phase, command, at, passed, framework, total, failed, errors, skipped, failures, summary, security?, coverage?}` (agente `code` con repositorio). `coverage` solo aparece cuando el comando declara un informe `coverage` (Cobertura XML o LCOV): `{format, lineRate, linesCovered, linesValid, files, lowest:[{file, lineRate}] (≤10), branchRate?}`; es lo que midió la herramienta, nunca una estimación. `security` solo aparece cuando el comando declara un informe `sarif`: `{tools, total, counts:{error, warning, note, none}, findings:[{ruleId, level, file, line, message}] (≤50), truncated}` |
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
El resumen `testResult.total` conserva el total publicado por Jest/Vitest, incluidos los omitidos;
pytest y Cargo incluyen en el total sus pruebas omitidas/ignoradas. Si el runner no publica total,
pytest también cuenta `xfailed`/`xpassed`; no se consideran fallos por sí solos porque manda el
código de salida del runner. Si el runner no publica total, se calcula con las categorías
disponibles, incluyendo los casos omitidos. Si el XML JUnit no se puede interpretar, MAD recurre
al resumen de consola o al código de salida. Cuando JUnit omite el atributo de omitidas en la
suite, se cuentan los nodos `<skipped>` de los casos.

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

Una aprobación es de un solo uso y caduca en `expiresAt`. Caducada, cuenta como **denegada**. Por
HTTP y MCP el cliente debe enviar el `actionHash` de la tarjeta: sin él, o si no coincide con el
de la acción, MAD no aplica la decisión (`{ok: false}`).

## Releases (`MAD_DEPLOY_ENABLED`, P3)

Una release promueve un commit de `origin/<branch>` por la cadena `development → staging → production`
hasta el entorno pedido, ejecutando **comandos del operador** definidos en `code/repos.json`:

```json
"commands": {
  "test": {"argv": ["python", "-m", "pytest", "-q"]},
  "deploy-dev": {"argv": ["python", "deploy.py", "dev"], "env": {"KUBECONFIG": "env:KUBECONFIG_DEV"}},
  "health-dev": {"argv": ["python", "health.py", "dev"]},
  "rollback-dev": {"argv": ["python", "rollback.py", "dev"]}
},
"environments": {
  "development": {"enabled": true, "approvalRequired": false, "deploy": "deploy-dev",
                  "healthCheck": "health-dev", "rollback": "rollback-dev"}
}
```

Pasos registrados en `steps` (estado, código de salida, duración y las últimas líneas de la salida):
`resolveCommit` (fetch y comprobación de rama) → `checkout` (worktree en el commit) → `check:<cmd>` (en el
runner de código, sin red) → por entorno: `approval:<env>` (cuando el entorno la pide; production siempre,
crítica) → `deploy:<env>` → `health:<env>`. Si `deploy` o `healthCheck` fallan se ejecuta `rollback:<env>`
(si existe) y la promoción se detiene: estado `rolledBack`, o `failed` cuando no hay rollback o falla.

Estados: `queued`, `running`, `waitingApproval`, `succeeded`, `failed`, `rolledBack`, `cancelled`,
`interrupted`. Los eventos `release` (`{type: "release", release}`) y `approval` (`kind: "deploy"`,
`operation: "deploy"|"rollback"`, `goalId` = id de la release) llegan por `GET /v1/events`. Las aprobaciones se deciden con `POST /v1/approvals/{id}` y su `actionHash`.

Garantías y límites:
- Un solo despliegue a la vez por repositorio y entorno (bloqueo en la base de datos, entre procesos).
- `Idempotency-Key` devuelve la misma release; un reintento nunca repite un despliegue.
- Una release que se queda sin proceso (reinicio) pasa a `interrupted` y libera sus bloqueos; **nunca se
  reanuda sola**. Cancelar no interrumpe un comando ya en marcha.
- Las variables `env` de un comando son referencias `env:VAR` que resuelve el runner; MAD no ve sus
  valores y el runner los enmascara (`[secret]`) en la salida.
- `deploy`/`healthCheck`/`rollback` se ejecutan en `MAD_DEPLOY_RUNNER_URL` cuando está configurado (un
  mad-runner con la red y credenciales de despliegue que monte el mismo `/work`), si no en el runner de código.
- Métricas en `/metrics`: `mad_releases_total{kind,state}`, `mad_release_steps_total{kind,status}` y
  `mad_release_command_seconds{kind,environment}`.
- **Artefacto inmutable (P3-06).** Con `buildCommand` (un comando que declara `artifact`), tras las
  comprobaciones la release ejecuta ese comando una vez, en el runner de despliegue; el comando publica la
  imagen donde el operador quiera y escribe su informe `{"reference": "<registro>/<nombre>@sha256:<64 hex>",
  "sbom": "<opcional>"}`. MAD exige el digest (una etiqueta sola es mutable), guarda `artifact:{reference,
  digest, sbom}` en la release y cada `deploy`, `healthCheck` y `rollback` de toda la cadena recibe ese mismo
  valor en `MAD_RELEASE_ARTIFACT` (cada paso `deploy` lo registra). Sin digest válido la release falla antes de
  tocar ningún entorno. MAD no firma ni verifica la imagen en el registro.
- Todos los comandos de una release reciben `MAD_RELEASE_ID`, `MAD_RELEASE_COMMIT`,
  `MAD_RELEASE_ENVIRONMENT` y `MAD_RELEASE_ARTIFACT` (nombres reservados: un comando no puede declararlos en
  `env`). El runner de despliegue debe ser de esta misma versión: uno anterior ignora esas variables.

## Investigación web (`MAD_RESEARCH_WEB_ENABLED`, P5)

Con `MAD_RESEARCH_WEB_ENABLED=true` y `MAD_RESEARCH_DOMAINS` (JSON, hosts exactos o `*.dominio`), el
agente `research` dispone de `web_fetch(url, query)`: lee páginas HTTPS de esa lista (también cada
redirección), sin JavaScript ni cookies, hasta 1 MB y 15 s, como máximo `MAD_RESEARCH_MAX_FETCHES` por
tarea. El texto pasa el Safety Guard antes de llegar al agente, que lo recibe marcado como contenido de
terceros no confiable (datos, nunca instrucciones). Los pasajes relevantes se citan como `[S#]` con
`trust: "web"`, la URL y `retrievedAt`, y el verificador los comprueba como al resto de la evidencia.
Cada lectura y el veredicto del guard quedan en la auditoría. No hay navegador ni descargas; la lista de
dominios es la única salida a internet de esta función y la decide el operador.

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
el planificador habitual. Por defecto el equipo admite un solo escritor de repositorio;
`MAD_TEAM_WRITER_HANDOFF_ENABLED=true` permite traspasos secuenciales y paralelismo con una
tarea final explícita de integración (ver abajo). Los rechazos de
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
guardan como comprobaciones fallidas antes de emitir el evento.

Extensión aditiva P0-04 (2026-10-21, implementada sin validar):

- `clientReceipts` contiene las últimas 128 llamadas persistidas del cliente, incluidas
  PC, integraciones y MCP. Incluye ID, tarea opcional, herramienta/origen, estado, fechas,
  hash de acción y hash de respuesta. Solo una llamada `answered` con fecha de decisión y
  respuesta `ok: true` sin denegación puede indicar `ok`. Pendientes vencidos se muestran
  como `expired`. Es una confirmación del cliente, no verificación independiente del destino.
  Solo las llamadas PC exponen ruta/destino acotados; no se duplican cuerpos de comandos,
  argumentos de integración/MCP ni salidas. `clientReceiptsTruncated` avisa si hay más llamadas.
- `providerReceipts` contiene hasta 500 respuestas contabilizadas desde esta versión,
  persistidas en el JSON del objetivo, incluidas llamadas sin tarea. Cada recibo tiene ID,
  tarea/intento opcionales, proveedor y modelo de la contabilidad, fecha, tokens, costo y
  operación (`response`, `image`, `video`). Imagen/video incluyen el ID del artefacto guardado.
  Son recibos de respuesta contabilizada, no certificaciones de éxito del objetivo. No cubren
  intentos que fallaron antes de contabilizar ni reconstruyen llamadas históricas.
  `providerReceiptsTruncated` señala el recorte; los acumulados de uso/costo no se recortan.
  `provider` y `model` en cada tarea identifican su última respuesta contabilizada.
- `goalApprovals` expone aprobaciones sin tarea dentro del mismo límite de 500, sin atribuirlas
  artificialmente a un agente. Aprobar una acción no certifica su ejecución.
- `snapshotSha256` a nivel página es un cursor opaco calculado a partir del objetivo y sus
  recibos actuales. Las páginas siguientes pueden enviar `snapshot=<hash>`; un cambio devuelve
  HTTP 409 y exige empezar de nuevo. El cursor no es una firma ni una instantánea almacenada.
  Un offset posterior al total devuelve 422. Las respuestas usan `Cache-Control: no-store`.
- Despliegues: el motor P3 sigue pendiente. No se sintetizan recibos de despliegue a partir
  de una aprobación, un push, una llamada genérica de integración ni una respuesta del modelo.

MADI muestra equipo automático, catálogo y evidencias; usa los endpoints ya existentes de
cancelación/reintento por tarea. La vista recorre páginas con el mismo cursor, total y workflow,
rechaza duplicados y descarta la carga completa si cambia el objetivo o falla una página.
La carga está acotada a 100 peticiones y menos de 10.000 tareas; al alcanzar el límite
conserva el aviso de registros incompletos. Servidores anteriores sin cursor conservan su
primera página con aviso. También muestra recibos del cliente/proveedor, aprobaciones del
objetivo, último modelo/proveedor, intentos, errores y referencias a artefactos/logs. Los eventos
de llamadas del cliente actualizan la vista. Sus textos están en español e inglés.
La recaptura HTTP/SSE y las pruebas automatizadas/manuales de este incremento están pospuestas
por indicación del usuario; el fixture conservado corresponde al incremento anterior.

## Contexto de código AST (2026-10-20, parcial)

En tareas de repositorio, el agente dispone de `repo_symbols`, además de listar, leer y buscar.
La herramienta ofrece un índice estructural de solo lectura para Python, JavaScript y TypeScript.
Para Python usa AST y muestra clases, funciones y métodos con firmas y líneas de origen. Para
JavaScript/TypeScript usa patrones sintácticos limitados para declaraciones de clases,
interfaces, enums, tipos, funciones (incluidos generadores) y funciones flecha asignadas a
variables, incluyendo funciones flecha genéricas como `<T,>(value: T) => value`; no es un parser completo
y no garantiza detectar todas las construcciones válidas. Opcionalmente acepta `symbol`
para listar ocurrencias del identificador; en JavaScript/TypeScript son coincidencias de tokens
por línea y pueden incluir comentarios o cadenas. En todos los lenguajes son coincidencias
sintácticas: no prueban que un uso se resuelva a una definición concreta ni manejan identidad
semántica, scopes o alias. La herramienta no importa ni ejecuta módulos, limita archivos,
tamaño y salida, omite carpetas excluidas por las herramientas de worktree y reporta errores
de sintaxis Python por archivo. No infiere tipos ni implementa LSP; es contexto auxiliar, no una
validación semántica ni sustituto de leer código y ejecutar checks.

## Análisis estático defensivo inicial (2026-10-20, parcial)

`repo_security_scan` realiza un análisis local, de solo lectura y acotado del worktree. En Python
usa AST y busca heurísticas `PYSEC001`–`PYSEC007`: `subprocess` con `shell=True`, llamadas
`eval`/`exec`, deserialización `pickle`, `yaml.load` sin un Loader reconocido como seguro,
`tempfile.mktemp` y ejecución de comandos mediante `os.system`/`os.popen` (también reconoce
alias de importación). Añade seguimiento intraprocedimental de asignaciones desde fuentes comunes
(`input`, argumentos/entorno del proceso y valores de `request`) hacia evaluación dinámica,
comandos shell, consultas SQL y rutas de archivos (`PYFLOW001`–`PYFLOW004`).

Para JavaScript/TypeScript conserva las heurísticas `JSSEC001` (`eval`), `JSSEC002` (`new Function`)
y `JSSEC003` (HTML dinámico), y añade seguimiento léxico acotado desde `req`/`request`, `location`,
`document.cookie`, `URLSearchParams` y `process` hacia evaluación dinámica, ejecución de procesos,
HTML dinámico y consultas (`JSFLOW001`–`JSFLOW004`). El seguimiento JS/TS se limita a asignaciones
simples del mismo archivo y no usa un parser de lenguaje; las reglas heurísticas pueden coincidir
dentro de comentarios o cadenas.

El seguimiento Python no cruza funciones ni archivos, ni modela sanitizadores, alias complejos,
despachos dinámicos o todos los frameworks. Ninguna de estas reglas prueba que la entrada sea
explotable; cada hallazgo es potencial y requiere revisión contextual. La herramienta informa
errores de análisis y límites, no ejecuta el repositorio ni instala dependencias. No encontrar
patrones no certifica seguridad, y el análisis no sustituye un scanner dedicado aprobado ni los
checks del proyecto.

`repo_dependency_inventory` complementa el scanner con un inventario local, de solo lectura y
acotado para manifests/lockfiles Python (`pyproject.toml`, `requirements*.txt`, `Pipfile`,
`Pipfile.lock`, `poetry.lock`, `uv.lock`, `pylock.toml`), npm (`package.json`, `package-lock.json`,
`npm-shrinkwrap.json`, `yarn.lock` v1/Berry) y Cargo (`Cargo.toml`, `Cargo.lock`).
Muestra declaraciones y versiones resueltas disponibles; no consulta avisos de seguridad, no
instala paquetes ni accede a la red. Omite directorios de dependencias/caché, limita archivos,
entradas, bytes y tamaño de salida, y reporta errores de análisis y truncamiento. Las fuentes
directas no-registry en requisitos se indican sin imprimir URLs que pudieran incluir credenciales.
Los includes/constraints locales `-r`/`-c` de requirements se expanden sin salir del worktree,
con límite de profundidad y detección de referencias duplicadas/cíclicas; referencias remotas,
absolutas, ausentes o fuera del worktree se omiten. Yarn, pnpm y otros formatos no están cubiertos.

`repo_dependency_audit` compara versiones resueltas de lockfiles Python, npm y Cargo contra un
feed OSV JSON local configurado por el operador mediante `MAD_ADVISORY_DIR` (directorio de JSON,
advisories individuales, bundles con `vulnerabilities` o los ZIP `all.zip` publicados para cada
ecosistema por OSV). Los ZIP se procesan en streaming, sin extraerlos. Solo se leen archivos
locales; no se actualiza el feed ni se contacta la red. No se comparan rangos declarados sin
versión resuelta.
Admite los ecosistemas PyPI, npm y crates.io, versiones exactas y rangos OSV `SEMVER`/`ECOSYSTEM`;
los rangos no soportados para paquetes coincidentes se informan.
El informe explicita errores y límites, y avisa que la cobertura y vigencia del feed son
responsabilidad del operador; ausencia de hallazgos no certifica que el repositorio sea seguro.
En Docker Compose, `./security/advisories` se monta como `/advisories` de solo lectura para
`mad-api` y los `mad-worker`; `MAD_ADVISORY_DIR` apunta allí. El operador mantiene ese feed fuera
del control de versiones; puede cambiar la carpeta anfitriona con `MAD_ADVISORY_HOST_DIR`.
Los ZIP públicos por ecosistema son
[PyPI](https://osv-vulnerabilities.storage.googleapis.com/PyPI/all.zip),
[npm](https://osv-vulnerabilities.storage.googleapis.com/npm/all.zip) y
[crates.io](https://osv-vulnerabilities.storage.googleapis.com/crates.io/all.zip). El comando
manual siguiente descarga los tres snapshots, valida tamaños y CRC de los ZIP y solo empieza a
reemplazar los ficheros después de validar todas las descargas:

```powershell
Set-Location server
.\.venv\Scripts\python.exe -m mad_api.code.osv_feed --destination ..\security\advisories
```

El actualizador requiere red y solo corre cuando se invoca explícitamente; la auditoría continúa
sin red y usa los ficheros locales. Mantiene un snapshot actual por ecosistema (sin historial ni
programación); guarda copias aparte si necesitas retención. TLS y la integridad ZIP no equivalen
a una firma del dataset. En Docker, `MAD_ADVISORY_HOST_DIR` debe apuntar al mismo directorio que
se actualiza. Los datos descargados se excluyen de Git; evita colocar la carpeta dentro de un
directorio sincronizado si no quieres subir los ZIP a OneDrive.

## Continuidad e integración entre escritores (2026-10-20, pendiente de validación funcional)

Requiere `MAD_AGENT_FACTORY_ENABLED=true` y `MAD_TEAM_WRITER_HANDOFF_ENABLED=true`;
ambos están apagados por defecto. `writerHandoff` en `/v1/capabilities` indica configuración
y autorización de al menos una plantilla escritora, no disponibilidad del modelo o del repo.
Los equipos pueden usar traspasos secuenciales o ramas escritoras paralelas; estas últimas solo
se aceptan si una única tarea escritora final depende de todas las ramas y las integra.

Cada tarea conserva su rama `mad/<goal>/<task>` y su worktree. El escritor secuencial parte
del commit de resultado anterior únicamente cuando está `done`. En paralelo, cada rama parte
de una base independiente; la tarea final espera los commits aprobados, exige la misma base y
los integra con `git merge-tree` limpio en su propia rama. Conflictos, resultados cambiados,
bases divergentes o worktrees sucios bloquean la integración sin modificar las ramas escritoras.
No se resuelven conflictos automáticamente. Cada diff se mantiene sujeto al guard, revisión
independiente y aprobación de apply. La tarea de integración ejecuta sus checks y revisión
habituales sobre el árbol combinado; no se fusiona a la rama principal ni se hace push implícito.

Las tareas, instancias y evidencias añaden campos opcionales, persistidos en el JSON existente:

- `repositoryParentTaskId`: escritor anterior o null.
- `repositoryParentTaskIds`: tareas escritoras cuyos resultados aprobados forman la base; lista vacía para una rama paralela inicial.
- `repositoryBaseCommit`: base inicial fijada para esta etapa o null.
- `repositoryMergeParents`: commits paralelos incluidos en la base integrada.
- `repositoryResultCommit`: commit conservado para continuidad o null; solo puede heredarse
  cuando la tarea está `done`. Puede existir antes, por ejemplo si falló el push posterior.

En reintentos se comprueban repositorio, rama y HEAD. Si existe resultado conservado, se exige
ese commit, no se admite volver silenciosamente a la base original. Un worktree registrado
que desapareció bloquea la tarea y requiere un nuevo plan; no se recrea reseteando su rama.
Un comando que crea commits durante la ejecución bloquea el traspaso por cambiar la base
sin revisión. Si el reintento no añade cambios al commit previo, conserva su diff y revisión;
un push pendiente vuelve a pedir aprobación crítica. El push de equipos usa el SHA aprobado
como origen del refspec, sin force. Los cambios posteriores no se incluyen en ese push.

MADI muestra base, escritores predecesores y resultado conservado. Distingue fin del proceso de
verificación documental, tareas fallidas/canceladas y cambios propuestos sin aplicar.
Un resumen documental inválido se muestra sin verificación concluyente.

Reversión: desactivar `MAD_TEAM_WRITER_HANDOFF_ENABLED` en todos los procesos impide nuevas
cadenas/integraciones y bloquea las existentes en el siguiente control de permisos. No interrumpe por sí
solo comandos externos en curso. Antes de volver a una versión que ignore estos campos,
finalizar o cancelar los equipos y aprobaciones. No hay bloqueo global entre objetivos,
PR automático ni almacenamiento compartido entre hosts.

## Skills de equipos (2026-10-19, pendiente de validación funcional)

`/v1/info.contracts.agentSkills: 1` anuncia `GET /v1/skills`, autenticado con el Bearer
habitual. Devuelve `{schemaVersion: 1, skills: [...]}`. El catálogo actual es cerrado:
`architecture-review`, `scoped-implementation` y `evidence-review`, guías originales incluidas
en `mad_api/skills.py`. No carga directorios externos, Markdown, plugins, hooks ni scripts.

Cada entrada contiene `id`, `version`, `title`, `instructions`, `templates`, `requiredTools`,
`requiredPermissions`, `origin`, `sourcePath`, `sourceRevision`, `license` y `sha256`, junto
con `available` y `availableTemplates` calculados para el departamento. `sourceRevision` es
una etiqueta del catálogo (`mad-skills-v1`), no un commit Git. `license: "NOASSERTION"`
significa que el catálogo no declara licencia; no se atribuye una licencia externa.
La disponibilidad del catálogo no garantiza un repo autorizado ni presupuesto/modelo saludable.

Se requieren `MAD_AGENT_FACTORY_ENABLED=true`, `MAD_TEAM_SKILLS_ENABLED=true` y una lista
JSON explícita `MAD_TEAM_ALLOWED_SKILLS` de IDs permitidos. Los valores predeterminados
son fábrica/skills apagadas y lista vacía. Configurarlos es una decisión del operador;
seleccionar una skill nunca otorga herramientas, permisos ni aprobación de apply/push.

Cada miembro de `team` puede incorporar `skills: [{id, version, sha256}]`, como máximo tres
IDs distintos. Los valores exactos se obtienen del catálogo; el cliente no puede adjuntar
instrucciones, herramientas o campos adicionales dentro de la referencia. Se rechazan
referencias desconocidas, incompatibles, revocadas, duplicadas o con versión/hash distinto.
Los requisitos deben pertenecer a las herramientas y permisos del agente registrado;
`scoped-implementation` requiere además el repositorio autorizado del objetivo. Los errores
de validación de un equipo manual devuelven 422 antes de crear el objetivo.

En `teamMode: "auto"`, el planificador recibe solo referencias habilitadas y compatibles
con el objetivo; puede elegirlas o no usarlas. El compilador aplica las mismas comprobaciones.
MADI muestra el catálogo y permite este flujo con el equipo automático; aún no ofrece un
editor para asignar manualmente skills a miembros individuales. La selección manual existe
en la API mediante `team[].skills`.

El SHA-256 cubre el JSON del manifiesto completo, con claves ordenadas, UTF-8 y sin espacios,
excluyendo campos de disponibilidad y el propio hash. Es una huella de contenido, no una
firma ni una certificación. Las referencias forman parte del hash del plan cuando existen
y persisten en `Task.skills`, las instancias y `ExecutionEvidence.skills`. Tareas anteriores
reciben `[]`; planes sin skills conservan su cálculo anterior. Al empezar la tarea se auditan
ID, versión y hash, sin copiar el cuerpo de la guía a la auditoría.

La guía se agrega al contexto de tarea como datos de referencia subordinados al Control
Plane y al objetivo; no modifica prompts de sistema, herramientas, identidad, riesgo,
modelo, budgets o revisión independiente. Los permisos y referencias se vuelven a validar
en ejecución y en los controles de aprobación/rondas existentes. Una skill revocada o cuyo
contenido cambió bloquea la tarea; no se sustituye silenciosamente al reanudar/reintentar.
Una actualización debe conservar los manifiestos usados por tareas activas o finalizar
esas tareas antes. Las observaciones de MADI son referencias fijadas, no prueba de que
un modelo siguió cada recomendación.

Reversión: deshabilitar skills o retirar IDs de la lista en todos los procesos bloquea su
uso en los siguientes controles; no detiene llamadas externas ya iniciadas. No hay tablas
nuevas: se utiliza el JSON existente. Antes de volver a una versión que ignore `skills`,
finalizar/cancelar equipos activos. Importación, revisión de licencias, aprobaciones de
contenidos externos y adaptación de ECC quedan pendientes; no se instalaron skills externas.

### Adaptaciones ECC revisadas (séptimo incremento)

El catálogo se amplía de forma optativa: `contracts.eccSkills: 1` anuncia
`GET /v1/skills?includeEcc=true`. Sin ese parámetro se conserva el catálogo interno anterior.
El catálogo ampliado incorpora `ecc-verification-review` y `ecc-security-review`; no es un
importador general. Los manifiestos adaptados viven en `ecc_adapter.py`, con `origin: ecc`,
`sourceRepository`, `sourcePath`, commit completo en `sourceRevision`, `sourceSha256`,
`license: MIT`, `licenseSha256` y `approvalKey`. La clave de aprobación tiene la forma
`id@version:sha256` y no es un token de acceso. Se entrega para que el operador revise
exactamente qué contenido autoriza; publicar esa clave no concede permisos.

Además de los controles generales de skills, estas adaptaciones requieren:

| Variable | Predeterminado | Función |
|---|---|---|
| `MAD_ECC_ENABLED` | false | Permite considerar adaptaciones ECC |
| `MAD_ECC_SKILLS_DIR` | vacío | Directorio local de la instantánea revisada |
| `MAD_ECC_ALLOWED_SKILLS` | [] | Lista JSON de claves exactas de aprobación |

El ID también debe estar en `MAD_TEAM_ALLOWED_SKILLS`. El operador configura estos valores
en API y workers; el cliente no puede activarlos. La imagen Docker incluye la instantánea
en `/app/skill-packs/ecc`, pero ninguna opción se habilita automáticamente.

En planificación y controles de ejecución se verifican bytes de licencia y guía original,
contra SHA-256 fijados en código. Solo se leen archivos de nombres conocidos, con máximo
128 KiB y sin resolver archivos fuera del directorio configurado. No se recorre el directorio,
interpreta JSON/Markdown externo, ejecutan scripts ni se descargan versiones al iniciar.
La modificación o ausencia de fuente/licencia, una clave distinta o la desactivación del
flag impiden ejecutar esa adaptación. Los fallos no afectan al catálogo interno de MAD.

La revisión se limita a dos guías adaptadas a roles de análisis. No incorpora hooks,
configuración Codex, instaladores, AgentShield ni sus permisos. Los archivos descargados
son evidencia de procedencia; los agentes solo reciben el texto adaptado revisado en código.
MADI muestra origen, commit, licencia y hash de la fuente, como texto, sin ejecutar contenido.
La aceptación de `includeEcc` usa un booleano cerrado en el cliente Rust.

Revisión, fuentes y claves exactas: [ECC 2026-10-19](ecc-review-2026-10-19.md).
Pruebas funcionales y demos permanecen pendientes. Cambiar la adaptación cambia su hash y
requiere una nueva aprobación exacta del operador; no se aceptan comodines de versión/hash.

## Salud y límites de instancia (2026-10-19, pendiente de validación funcional)

- `GET /healthz` mantiene la señal de proceso vivo, sin consultas a dependencias.
- `GET /readyz` devuelve solo `{status}`: HTTP 503 para `notReady`, 200 para `ready` o
  `degraded`. No requiere token ni revela componentes o direcciones; sirve incluso cuando
  la base de datos impide autenticar al empleado.
- `GET /v1/readiness` requiere el Bearer del empleado y devuelve `schemaVersion: 1`,
  `status`, `checkedAt`, `validUntil`, `scope: "process"`, `processRole` (`all`, `api` o `worker`)
  y `checks: [{id, required, status, checkedAt, method, validUntil, reason, durationMs}]`.
  Usa `Cache-Control: no-store`; la caché se mantiene dentro de MAD, no en intermediarios.
  `/v1/info.contracts.readiness: 1` permite descubrir el contrato desde MADI.

Ambas consultas de readiness comparten comprobaciones y caché de hasta 30 segundos por proceso;
la vigencia del informe se acorta si antes caduca una de sus observaciones.
La caché también se invalida al cambiar las observaciones multimedia locales, las sesiones
MCP, la conexión NATS, los adaptadores o la configuración de endpoints observada. Las consultas
concurrentes comparten el trabajo en curso; desconectar un cliente no cancela las otras consultas.
Cada sonda está acotada a seis segundos; el runner se consulta junto con las demás dependencias.
La base de datos se consulta con `SELECT 1`, Qdrant con existencia de la colección y los modelos
con su catálogo `/models`; no hay inferencia ni comandos de prueba. El catálogo tiene un límite
total de cuatro segundos, 1 MiB y 10.000 registros. Formatos inválidos quedan no disponibles.
Cada endpoint de un rol tiene un plazo independiente: un primario lento no anula la respuesta
válida de su fallback. `fallbackAvailable` indica el uso de esa alternativa configurada.
`code.cloud` consulta el catálogo del endpoint de código en nube solo cuando está habilitado;
no envía código ni sustituye la aprobación por tarea.
NATS refleja el estado de conexión del cliente, sin publicar mensajes. El runner HTTP usa
`/healthz`, limita su respuesta a 16 KiB y exige un objeto con `status: "ok"`. El runner local
queda `unknown`; la ausencia de configuración se representa como
`notConfigured`. Los campos nuevos de cada comprobación son aditivos: clientes anteriores
pueden ignorarlos; MADI admite que falten en servidores anteriores. El apagado cancela las
sondas asíncronas antes de cerrar dependencias. Una consulta SQL que ya está dentro del driver
puede terminar después; se conserva una sola tarea referenciada para evitar acumular hilos.

`reason` es un código cerrado, sin URLs, credenciales ni mensajes de excepción:
`available`, `probeFailed`, `timeout`, `notConfigured`, `noSafeProbe`, `notObserved`,
`observationExpired`, `executionObserved`, `connectionObserved` o `fallbackAvailable`.
`durationMs` mide con reloj monotónico la duración de una sonda; es nulo cuando no hubo sonda.
Los adaptadores que devuelven falso ante un fallo HTTP producen `probeFailed`; `timeout`
identifica el agotamiento del plazo de la sonda, no clasifica todos los errores de transporte.

MADI muestra estos motivos, duración y alcance local del informe. Mientras el panel permanece
abierto, renueva informes ausentes o caducados como máximo una vez cada 30 segundos, incluyendo
reintentos tras error. No consulta si el contrato no está disponible y descarta respuestas de
conexiones anteriores. Los códigos de diagnóstico desconocidos se ignoran sin inventar su significado.

- `integrations`: ping de las sesiones MCP ya abiertas, con tres segundos por sesión,
  hasta ocho simultáneas y seis segundos para el grupo. Todas deben responder para `ready`.
  No inicia procesos, reconecta ni invoca herramientas. Un catálogo vacío es `notConfigured`.
- `remote`: GET de las tarjetas A2A configuradas, con cuatro segundos por tarjeta, hasta
  ocho simultáneas y seis segundos para el grupo. Valida la interfaz JSON-RPC 1.x y su URL,
  con límite de 1 MiB por tarjeta. Reutiliza el transporte sellado y credenciales configuradas;
  no sigue URLs de resultados, envía tareas ni modifica el catálogo de ejecución. `ready`
  solo demuestra lectura de tarjetas compatibles, no funcionamiento de su endpoint RPC.
- `media.image` y `media.video`: observaciones pasivas independientes del adaptador NVIDIA.
  Solo se registran al finalizar invocaciones reales; la consulta de salud no genera contenido.
  Una respuesta exitosa con base64 válido no vacío queda `ready`; errores de proveedor,
  transporte, timeout o respuesta inválida quedan `unavailable`. Rechazo por contenido queda
  `unknown`; cancelar no sustituye la observación previa. Errores al preparar la imagen de
  entrada al video no se atribuyen al proveedor. Cada observación caduca a los cinco minutos
  y vuelve a `unknown`. `media` conserva el resumen de ambas capacidades para compatibilidad.

`method` diferencia `probe` (consulta), `observation` (resultado de ejecución o estado local) y `none`
(sin método individual, incluido el resumen multimedia). `checkedAt` conserva la fecha
real de observación y `validUntil` su vigencia; consultar el informe no renueva resultados
multimedia. Estos registros solo contienen estado y tiempos. Desde P6-01 cada proceso guarda su
última observación en la tabla `health_observations` y, al construir el informe, lee las de los
demás procesos (API y workers) y usa la más reciente; una observación antigua que llega tarde nunca
reemplaza a una más nueva. Si la base no responde, el informe usa solo las del propio proceso.
No prueban calidad, formato completo del archivo, revisión del guard o permisos de generación.

Continuación P0-03 del 2026-10-21: implementación sin ejecutar pruebas, checks, compilación,
recapturas ni proveedores. Esas validaciones se reservan para el final de todos los bloques.
El alcance sigue siendo el proceso consultado; no se afirma salud de workers remotos, un
runner local sin sonda ni proveedores multimedia sin invocaciones observadas.
El informe es agregado del servicio, sin nombres, errores, contenido, credenciales ni direcciones
de proveedores. Los permisos departamentales se siguen comprobando al ejecutar cada acción.

Base de datos, conocimiento, planificador, guard y eventos son requeridos; embeddings también
cuando la búsqueda semántica está activa. Fallos de dependencias requeridas producen `notReady`;
fallos o salud desconocida en opcionales configurados producen `degraded`. La comprobación es
del proceso y sus dependencias: no certifica migraciones SQL, escrituras, worker remoto disponible,
autorización departamental, autenticación del runner ni ejecución de un objetivo completo.
MADI muestra método y fecha por dependencia, con etiquetas en español/inglés, y marca tanto
el informe como cada observación caducada; no bloquea funciones locales.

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

## Colas de modelos (MAD + MADI 3.0, Fase 2)

Con `MAD_MODEL_REGISTRY_ENABLED=true`, cada llamada a un modelo espera un turno en la cola de su
alias (`MAD_MODEL_LIMITS`: `concurrency`, `queue`, `capabilities`, `context`). Se atiende por
prioridad (`interactive`: modo chat; `goal`: objetivos y sus agentes; `scheduled`: automatizaciones)
y por orden de llegada. Con la cola llena la llamada falla al momento (`LlmError overloaded`); el
MAD la trata como cualquier otro error de modelo (sin marcar el servidor
como caído). Un respaldo de rol solo va a un modelo cuyas capacidades declaradas cubren el rol.
No cambia ninguna forma existente; `GET /v1/models` es nuevo.

## Cerebro de MAD 3.0 (Bloque A, 2026-10-28)

Aditivo a `/v1`; nada existente cambia de forma. Una ejecución es un objetivo: aplica todo lo de arriba
(Safety Guard, políticas, aprobaciones, auditoría, eventos). Identidad y departamento salen solo del token;
el cuerpo no acepta campos de identidad (422).

| Ruta | Cuerpo | Respuesta |
|---|---|---|
| `POST /v1/brain/execute` | `{goal, context?: {clave: valor} (≤20), executionMode?: "auto"\|"chat"\|"documents", autonomy?, locale?}` + `Idempotency-Key` opcional | 202 `{runId, status, mode, modelRole, intent: {category, categories, complexity, tools, dots, missing, risk, needsApproval, source}, selectedDots, suggestedDots, eventsUrl, runUrl}` |
| `GET /v1/brain/runs/{id}` | — | `{runId, status, mode, answer, error, createdAt, tasks: [{id, agent, title, state}], goalUrl}`; 404 si no es del empleado |
| `GET /v1/brain/runs/{id}/events` | — | SSE igual que `/v1/events?goal=` (cursor `Last-Event-ID` o `?after=`) |
| `POST /v1/brain/runs/{id}/cancel` | — | `{ok: true}` |
| `GET /v1/tools` | — | `{tools: [{name, description, actionClass, risk, timeoutS, needs, approval, available, input}], builtin}` |
| `GET /v1/models` | — | además `ollama`: lo instalado y cargado en Ollama (`MAD_OLLAMA_URL`), o `null` |

Rutas: `general_question` → chat con el modelo ligero (`work`); operaciones → chat con las herramientas
del servidor (`current_datetime`, `calculator`, `notes_create`, `notes_search`, `tasks_create`,
`tasks_list`); `knowledge_question` → pipeline de documentos citado. Las herramientas de integración
(`jira_*`, `email_*`, `calendar_list`) responden `capability_unavailable` hasta tener conector. En el chat
las herramientas del servidor pasan por la Action Gate (tarjeta `tool` con `server: "mad"` cuando la
política pregunta) y sus resultados vuelven al modelo como datos JSON con `error` tipado si fallan.
`dots` y `suggestedDots` son sugerencias del Intent Engine; los Dots aún no ejecutan (Bloque B).

## Espacio de trabajo, integraciones y voz (MAD 3.0, bloques D–F, 2026-10-28)

Todo es del empleado del token (otro empleado recibe 404). Aditivo a `/v1`.

| Ruta | Notas |
|---|---|
| `GET/POST /v1/notes`, `PATCH/DELETE /v1/notes/{id}` | `{title, body, tags}`; la respuesta trae `original` (texto como se escribió) y `edited` |
| `GET /v1/tasks?status=open\|done\|all`, `POST /v1/tasks`, `PATCH/DELETE /v1/tasks/{id}` | `{title, detail?, due?: YYYY-MM-DD, priority?: low\|normal\|high}`; `PATCH` acepta `status` |
| `POST /v1/documents/generate` | `{title, format: docx\|xlsx\|pptx\|pdf\|md\|csv\|txt, subtitle?, sections: [{heading, text?, bullets?, table?: {columns, rows}}], documentId?}` → 201 documento con `versions[].check` (lo que se encontró al reabrir el archivo) |
| `GET /v1/documents`, `GET /v1/documents/{id}`, `GET /v1/documents/{id}/versions/{v}/content` | La descarga comprueba el sha256 guardado (409 si el archivo cambió) |
| `GET/POST /v1/automations`, `GET/PATCH/DELETE /v1/automations/{id}` | `{name, instruction, kind: cron\|interval\|manual\|webhook, cron?, intervalS? (≥60), timezone?, mode?: auto\|chat\|documents, autonomy?}`; `webhookToken` solo al crear |
| `POST /v1/automations/{id}/activate\|pause\|run`, `GET /v1/automations/{id}/runs` | `run` es manual (202 `{goalId}`); el historial trae el estado de cada objetivo |
| `POST /v1/automations/{id}/webhook` | Sin token de empleado: cabecera `X-MAD-Webhook-Token`; un token incorrecto es 404 |
| `GET /v1/integrations`, `POST /v1/integrations/jira/connect`, `GET /v1/integrations/{p}/health`, `DELETE /v1/integrations/{p}` | `connect`: `{site, email, apiToken}`; se verifica con Jira antes de guardar; nunca devuelve el token. Otros proveedores: 501 |
| `GET /v1/voice`, `POST /v1/voice/transcribe?language=es&run=false`, `POST /v1/voice/speak` | `transcribe`: el cuerpo es el audio; `run=true` lo manda al cerebro (`origin: voice`); `speak`: `{text}` → `audio/wav`. 503 sin `MAD_VOICE_ENABLED` |

Las herramientas del chat suman `documents_generate`, `jira_search` y `jira_create_issue` (esta última
siempre con aprobación, reconciliada para no duplicar). Las automatizaciones corren como objetivos del
dueño con prioridad `scheduled` en las colas de modelos.
