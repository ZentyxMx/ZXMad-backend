# MAD: contexto integral del proyecto

Fecha de revisión: **18 de octubre de 2026**. Repositorio revisado: `mad`, rama `main`, commit `80b1f5dfa7f9882452bf131419fd71878bd68201` del 16 de octubre de 2026.

Este documento reúne el propósito, la arquitectura, los flujos, los componentes, los datos, la API, la operación y el estado del proyecto. Está basado en el código y la configuración de esta revisión. Cuando una afirmación procede de pruebas históricas o del plan, se identifica como tal. No certifica que la VM, los proveedores externos ni los servicios estén funcionando actualmente.

El alcance es **MAD**. **MADI** es el cliente de escritorio que vive en otro repositorio; aquí se explica su contrato con MAD, sin atribuirle una revisión completa de su implementación.

## Índice

1. [Producto y límites](#1-producto-y-límites)
2. [Arquitectura](#2-arquitectura)
3. [Modo documentos](#3-modo-documentos)
4. [Modo chat y acciones locales](#4-modo-chat-y-acciones-locales)
5. [Agentes y modelos](#5-agentes-y-modelos)
6. [Programación y proyectos](#6-programación-y-proyectos)
7. [Políticas y aprobaciones](#7-políticas-y-aprobaciones)
8. [Datos, RAG y memoria](#8-datos-rag-y-memoria)
9. [API, eventos e integraciones](#9-api-eventos-e-integraciones)
10. [Concurrencia y recuperación](#10-concurrencia-y-recuperación)
11. [Estructura del repositorio](#11-estructura-del-repositorio)
12. [Configuración y despliegue](#12-configuración-y-despliegue)
13. [Pruebas y observabilidad](#13-pruebas-y-observabilidad)
14. [Historia y estado](#14-historia-y-estado)
15. [Límites y discrepancias](#15-límites-y-discrepancias)
16. [Fuentes y lectura recomendada](#16-fuentes-y-lectura-recomendada)

El [anexo técnico](contexto-proyecto-anexo.md) contiene el inventario extraído del código: rutas HTTP, configuración `MAD_*`, tablas y archivos de pruebas.

## 1. Producto y límites

**MAD — Multi-Agent Development** es un servicio corporativo de IA multiagente. Un empleado presenta un objetivo; MAD decide cómo resolverlo, coordina especialistas, consulta información y produce respuestas o artefactos bajo políticas, presupuesto y aprobaciones humanas.

La decisión central del proyecto es que **MAD es el Control Plane**: el lugar donde se aplican identidad, permisos, riesgo, presupuesto, auditoría y coordinación. El modelo propone acciones; el código de MAD decide cuáles se permiten.

| Actor o componente | Responsabilidad |
|---|---|
| Empleado | Presentar objetivos, elegir contexto y decidir aprobaciones. |
| Administrador de departamento | Gestionar empleados y restringir políticas de su departamento. |
| Operador | Configurar infraestructura, modelos, repositorios, comandos e integraciones. |
| MAD | Planificar, ejecutar, verificar, contabilizar y auditar. |
| MADI | Mostrar conversación, tareas, costos y aprobaciones; ejecutar herramientas en el PC cuando corresponde. |
| Modelos | Generar planes, razonamiento, llamadas a herramientas, código o contenido. |
| Servicios externos | Aportar inferencia, herramientas MCP o agentes A2A según configuración. |

El producto reúne dos experiencias:

- **Documentos:** resolver objetivos apoyándose en la base de conocimiento, con evidencias y citas `[S#]`, síntesis y verificación cuando hay citas, evidencia y presupuesto.
- **Chat:** conversar con conocimiento general, consultar documentos cuando ayuda y utilizar herramientas. Puede delegar programación al agente `code` o solicitar acciones al cliente del empleado.

También incluye generación de documentos, imágenes y video, análisis de imágenes, memoria personal y compartida, creación/importación de proyectos y administración por departamento. Su disponibilidad depende de modelos, configuración y políticas.

Fuentes: [decisiones del proyecto](../CLAUDE.md), [plan maestro](plan-maestro.md), [modelos de dominio](../server/mad_api/models.py).

## 2. Arquitectura

El backend usa Python, FastAPI y una orquestación propia asíncrona. En Docker, LiteLLM actúa como intermediario de inferencia; PostgreSQL mantiene el estado; Qdrant indexa conocimiento y memoria; NATS transporta eventos. Las pruebas y ediciones de repositorios utilizan un servicio de ejecución separado.

```mermaid
flowchart LR
    client["MADI y otros clientes"] -->|"HTTP y Bearer"| api["mad-api"]
    api -->|"SSE"| client
    api -->|"Coordina objetivos"| brain["Brain en API o workers"]
    brain -->|"Estado, permisos y auditoría"| sql[("PostgreSQL o SQLite")]
    brain -->|"Conocimiento y memoria"| qdrant[("Qdrant")]
    brain -->|"Inferencia por rol"| proxy["LiteLLM"]
    proxy -.->|"Modelos configurados"| models["vLLM, Ollama o NVIDIA"]
    brain -->|"Comandos autorizados"| runner["mad-runner"]
    runner -->|"Lee y modifica"| worktrees["Worktrees compartidos"]
    brain -->|"Respuestas, diffs y medios"| artifacts["Volumen de artefactos"]
    brain -.->|"Publica eventos"| nats["NATS JetStream"]
    nats -.->|"Distribuye eventos"| api
    brain -.->|"Herramientas y delegación"| external["Servidores MCP y agentes A2A"]
    brain -.->|"Imagen y video"| media["API multimedia NVIDIA"]
```

El diagrama combina despliegues alternativos: SQLite y Qdrant embebido corresponden al modo local; PostgreSQL, Qdrant servidor y NATS al stack Docker. `Brain` representa un componente de software dentro de los procesos, no un microservicio adicional. `local.ps1` llama directamente a NVIDIA y usa un bus en memoria.

| Capa | Implementación |
|---|---|
| API y validación | FastAPI, Pydantic, Uvicorn; API estable `/v1`. |
| Agentes | `ToolLoopRunner`, protocolo `AgentRunner`, herramientas con esquema y bucle `async`. |
| Persistencia | SQLAlchemy 2, PostgreSQL/SQLite, Alembic. |
| Búsqueda | Qdrant, vectores dispersos de estilo BM25 y densos opcionales, fusión RRF. |
| Inferencia | Cliente HTTP compatible con OpenAI; dialectos `vllm` y `nvidia`. |
| Eventos | SSE hacia clientes; NATS JetStream o memoria dentro del servidor. |
| Integraciones | SDK MCP; cliente y servidor A2A JSON-RPC. |
| Archivos | Pillow, pdfplumber y extracción DOCX; sandbox propio. |
| Operación | Docker Compose y PowerShell; Caddy en la variante VM. |
| Observabilidad | Prometheus, logs JSON y OpenTelemetry opcional. |

`pyproject.toml` admite Python `>=3.12,<3.14`; la imagen Docker utiliza Python 3.13. Las versiones declaradas en archivos son configuración del proyecto, no una comprobación del catálogo actual de los proveedores.

Fuentes: [main.py](../server/mad_api/main.py), [pyproject.toml](../server/pyproject.toml), [Compose](../docker-compose.yml).

## 3. Modo documentos

Un objetivo es una unidad persistente de trabajo con propietario, departamento, presupuesto, tareas, evidencias, respuesta y artefactos.

```mermaid
flowchart TD
    request["Objetivo y adjuntos"] --> inputGuard{"Safety Guard permite entrada"}
    inputGuard -->|"No o sin veredicto"| blocked["Objetivo fallido"]
    inputGuard -->|"Sí"| planner["Planificador propone tareas"]
    planner --> validate["Validar DAG, agentes, profundidad y límites"]
    validate --> estimate["Estimar costo y aplicar políticas"]
    estimate --> advisor{"Autonomía advisor"}
    advisor -->|"Sí"| proposed["Plan propuesto: espera execute"]
    advisor -->|"No"| execute["Ejecutar tareas listas en paralelo"]
    proposed --> execute
    execute --> synthesis["Sintetizar resultados y citas"]
    synthesis --> outputGuard["Safety Guard sobre respuesta"]
    outputGuard --> verify["Verificar afirmaciones si hay citas, evidencia y presupuesto"]
    verify --> repair["Corregir si corresponde y repetir controles"]
    repair --> result["Estado final, respuesta, verificación y artefactos"]
```

Las flechas posteriores al guard representan el camino permitido. Las llamadas pueden fallar, cancelarse o quedar esperando aprobación/presupuesto; se omiten esas ramas para mantener legible el flujo.

El plan es un **DAG**, un grafo dirigido sin ciclos: cada tarea declara las tareas de las que depende. Dos búsquedas independientes pueden correr al mismo tiempo y alimentar después a un analista. El validador rechaza identificadores duplicados, agentes inexistentes, dependencias inválidas, ciclos y exceso de profundidad o tareas.

Cada tarea tiene estado, intentos, modelo, uso, costo, resultado, error, log, riesgo y referencias a evidencias/artefactos. Las de código pueden incluir pruebas y diff. Si una tarea falla, se cancelan las pendientes que dependen de ella; un reintento puede restablecer las dependencias canceladas.

Estados de objetivo: `planning`, `proposed`, `running`, `paused`, `synthesizing`, `verifying`, `done`, `failed`, `cancelled`.

Estados de tarea: `queued`, `running`, `waitingApproval`, `waitingUser`, `done`, `failed`, `cancelled`.

La verificación clasifica afirmaciones como `supported`, `unsupported` o `contradicted`. Por defecto hay una ronda de corrección. **`done` significa que el flujo terminó; no garantiza cero afirmaciones sin respaldo ni que todas las tareas terminaran correctamente.** El cliente debe mirar `verification`, errores y resultados de tareas.

Fuentes: [pipeline](../server/mad_api/brain/goals.py), [validador](../server/mad_api/plan.py), [síntesis y verificación](../server/mad_api/brain/answer.py).

## 4. Modo chat y acciones locales

El chat ejecuta una conversación con herramientas. El historial se construye siguiendo `followUp` entre objetivos del mismo empleado. El código limita el historial a 12 turnos y el bucle de herramientas a 15 rondas.

Las acciones sobre el PC no se ejecutan directamente en el servidor. MAD guarda una llamada pendiente `client`, la comunica por SSE y espera el resultado que envía MADI.

```mermaid
sequenceDiagram
    participant Empleado
    participant MADI
    participant MAD
    participant BaseDatos
    Empleado->>MADI: Solicita una acción
    MADI->>MAD: POST /v1/goals con mode chat
    MAD->>MAD: Guard, modelo y clasificación de acción
    MAD->>BaseDatos: Guarda pendiente client
    MAD-->>MADI: SSE clientCall con confirm y actionClass
    MADI->>Empleado: Presenta confirmación cuando corresponde
    Empleado->>MADI: Permite o deniega
    MADI->>MADI: Ejecuta la herramienta autorizada
    MADI->>MAD: POST /v1/client-calls/{id}/result
    MAD->>BaseDatos: Conserva el resultado durable
    MAD->>MAD: Revisa afirmaciones y aplica Guard
    MAD-->>MADI: Respuesta y estado de ejecución
```

El diagrama muestra una acción autorizada que requiere confirmación. Las lecturas permitidas no necesitan ese paso; una denegación o caducidad no ejecuta la acción. Las llamadas al cliente caducan a los 10 minutos.

| Herramientas | Función y autorización |
|---|---|
| `pc_list`, `pc_read`, `pc_search` | Consultar archivos; se clasifican como lectura. |
| `pc_open` | MAD la clasifica como lectura; su contrato indica que lanzar programas pide confirmación en el cliente. |
| `pc_write`, `pc_edit`, `pc_mkdir`, `pc_move` | Cambios locales; viajan con confirmación según política. |
| `pc_delete`, `pc_run` | Papelera y comandos; requieren especial control y confirmación. |
| `int_*` | Integraciones del cliente; solo `access: read` cuenta como lectura. |
| `mcp_*` del cliente | Herramientas ofrecidas por MADI; piden confirmación. |
| `code_task` | Delegación al flujo de código de MAD cuando está disponible. |
| `kb_search` | Consulta de conocimiento del departamento. |

El departamento puede desactivar las acciones del PC mediante `disabledAgents: ["pc"]`. Los esquemas de `clientTools` llegan en el objetivo; sus anotaciones no se convierten automáticamente en permisos.

Hay dos contextos de programación diferentes:

- **`repo`:** repositorio que conoce MAD. El agente trabaja en un worktree del servidor, con pruebas y aprobación de diff/push.
- **`localProject`:** carpeta abierta por el cliente en el PC. MAD recibe identidad y metadatos; accede mediante herramientas `pc_*`. En este contexto no ofrece `code_task`.

Según el contrato documentado, MADI puede mantener una autorización de «Aceptar ediciones» dentro del proyecto local; papelera y PowerShell siguen preguntando, y el modo «Plan» rechaza cambios. MAD conserva su clasificación `confirm`. La implementación de esa autorización pertenece al repositorio de MADI.

El chat revisa sus afirmaciones de ejecución usando resultados persistidos de herramientas y diffs/commits. Una respuesta anterior del asistente no cuenta como evidencia de que una acción ocurrió. Si la revisión falla, intenta corregir la respuesta o comunica el estado comprobable.

Fuentes: [chat](../server/mad_api/brain/chat.py), [herramientas y reglas](../server/mad_api/chat_mode.py), [comprobantes de ejecución](../server/mad_api/chat_execution.py), [contrato de cliente](api.md).

## 5. Agentes y modelos

Los **agentes** son especialidades de trabajo; los **roles de modelo** seleccionan la inferencia. No hay un modelo distinto obligatorio por cada agente.

| Agente | Trabajo | Rol de modelo del agente |
|---|---|---|
| `retriever` | Buscar evidencias para una subpregunta concreta. | `work` |
| `research` | Investigar en la base y preguntar si falta información. | `work` |
| `analyst` | Combinar resultados, comparar y analizar. | `plan` |
| `docs` | Redactar documentos Markdown como artefactos. | `plan` |
| `code` | Producir código o trabajar sobre repositorios. | `code`, con excepciones autorizadas |
| `image` | Generar imágenes mediante herramientas multimedia. | `plan` |
| `video` | Animar una imagen mediante el proveedor de video. | `plan` |
| `vision` | Inspeccionar imágenes mediante la herramienta de visión. | `plan`; la herramienta usa `vision` |
| `mcp` | Usar servidores MCP autorizados. | `plan` |
| `scrum` | Usar herramientas MCP etiquetadas para gestión de trabajo. | `plan` |
| `ops` | Usar herramientas MCP etiquetadas para operaciones. | `plan` |
| `remote` | Delegar a agentes externos A2A. | `plan` |

El registro declara capacidades, herramientas, riesgo, permisos, entradas y salidas. El planificador solo recibe los agentes disponibles para el departamento y la configuración.

Configuración versionada de `litellm/cloud.yaml`:

| Alias | Modelo configurado |
|---|---|
| `mad-plan` | `nvidia/nemotron-3-super-120b-a12b` |
| `mad-work` | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| `mad-guard` | `nvidia/nemotron-3.5-content-safety` |
| `mad-vision` | `nvidia/nemotron-3-nano-omni-30b-a3b-reasoning` |
| `mad-embed` | `nvidia/nemotron-3-embed-1b` |
| `mad-code-cloud` | `nvidia/nemotron-3-super-120b-a12b` |
| `mad-code` en `-PcCode` | `ollama_chat/qwen3:8b` |

Esta tabla describe el archivo, no disponibilidad ni precios actuales. En modo GPU el operador selecciona los repositorios de modelos. `work` puede recurrir a `plan`; el código no se cambia libremente a otro proveedor. Una selección explícita de `chatModel` es estricta, sin respaldo silencioso.

El bucle propio reemplazó CrewAI. `AgentRunner` permite inyectar un runner alternativo, útil para pruebas. Cada especialista recibe herramientas con esquemas, ejecuta llamadas y devuelve resultado, uso y modelo; el Brain controla dependencias, límites, cancelación y aprobaciones.

Fuentes: [registro](../server/mad_api/registry.py), [runner de agentes](../server/mad_api/agents.py), [router](../server/mad_api/router.py), [aliases nube](../litellm/cloud.yaml).

## 6. Programación y proyectos

El operador registra repositorios por departamento, rama base, comandos permitidos y opciones de push/delegación. MAD crea un espejo Git y un worktree por tarea en la rama `mad/<goal>/<task>`.

```mermaid
flowchart TD
    repo["Repositorio permitido"] --> tree["Worktree aislado por tarea"]
    tree --> provider["Modelo propio o aprobación de proveedor externo"]
    provider --> edits["Leer, editar y escribir archivos"]
    edits --> tests["Comandos de pruebas en mad-runner"]
    tests --> passed{"Pruebas pasan"}
    passed -->|"No, quedan intentos"| edits
    passed -->|"No, límite agotado"| failed["FAILED_AUTOFIX_LIMIT y diff para revisión"]
    passed -->|"Sí"| regression["Regresión y Safety Guard del diff"]
    regression --> apply["Aprobación apply"]
    apply -->|"Permitida"| commit["Commit en rama de tarea"]
    apply -->|"Denegada"| retained["Diff conservado sin aplicar"]
    commit --> push["Push opcional con aprobación crítica"]
    push --> remote["Rama de tarea en el remoto"]
```

Por defecto hay hasta **5 intentos**. Se ejecuta `testCommand`, después los comandos de regresión `verify`. Los parsers contemplan pytest, cargo, Jest/Vitest, Go y JUnit. Un repositorio importado sin comandos no equivale a uno con pruebas ejecutadas.

`mad-runner` recibe el repositorio, nombre del comando y worktree, autentica con token y resuelve el comando desde su propia configuración. En Docker usa red interna, raíz de solo lectura, usuario sin root, capacidades eliminadas y límites de procesos/CPU/memoria. Las dependencias necesarias se incorporan al construir su imagen porque no instala paquetes durante la ejecución sin red.

**`apply` crea un commit en la rama de la tarea. No integra automáticamente en `main` ni cambia la carpeta abierta por el usuario.** `push` publica esa rama si el operador lo habilitó y el empleado lo aprueba.

Tres vías de inferencia de código:

| Vía | Condiciones |
|---|---|
| Modelo propio | Endpoint de código configurado; GPU servidor o `-PcCode`. |
| NVIDIA | `-NvidiaCode`, sin modelo propio, repo `cloudCode: true` o proyectos habilitados; aprobación crítica por tarea. |
| Claude Code | Repo `claudeCode: true`, servicio/ejecutable configurado y aprobación crítica `delegate` por tarea. |

La delegación a Claude está restringida a herramientas de archivos; las pruebas siguen en el runner. Las aprobaciones externas informan que el código sale de la organización.

Proyectos y contexto:

| Modalidad | Resultado |
|---|---|
| Repo del operador | Trabaja sobre la referencia Git configurada; los cambios locales sin commit no forman parte del clon. |
| `POST /v1/projects` | Crea carpeta, plantilla, `ARCHITECTURE.md`, Git en `main` y registro departamental. |
| `POST /v1/repos/import` | Importa una copia de archivos de texto; sin comandos ejecutables ni push, sin modificar el origen local. |
| `localProject` | Edición mediante el cliente, fuera del flujo de worktrees de MAD. |

Hay plantillas de **SvelteKit 2/Svelte 5**, **Next.js 15/React 19** y una base **Node/TypeScript/Vitest** para arquitectura personalizada. Son plantillas para proyectos generados, no el frontend del servicio MAD.

Configuración versionada observada: `code/repos.json` contiene `madi`, rama `main`, `push: true`, `claudeCode: false` y comandos `test`/`check`. `code/repos.nvidia.json` tiene el catálogo vacío; los proyectos creados dinámicamente pueden registrarse aparte.

Fuentes: [flujo de código](../server/mad_api/brain/code_flow.py), [servicio](../server/mad_api/code/service.py), [runner](../server/mad_api/runner.py), [plantillas](../server/mad_api/project_templates), [repositorios](../code/repos.json).

## 7. Políticas y aprobaciones

El Policy Engine clasifica las acciones como `READ`, `WRITE`, `EXTERNAL_SIDE_EFFECT`, `DESTRUCTIVE` o `ADMIN`, con riesgo `low`, `medium`, `high` o `critical`.

| Autonomía | Comportamiento general |
|---|---|
| `advisor` | Propone el plan; las lecturas se permiten y los cambios ordinarios se deniegan. Las acciones críticas siguen la regla de preguntar. |
| `assistant` | Permite riesgo bajo/medio y pregunta ante riesgo alto. Es el valor por defecto. |
| `autonomous` | Permite bajo/medio y alto cuando satisface los permisos requeridos; las acciones críticas siguen preguntando. |

Las etiquetas de secretos, producción, pagos, destrucción, cambios de permisos, despliegue, publicación, salida de datos o push elevan una acción a crítica. Las reglas específicas de PC/MCP pueden imponer confirmaciones adicionales. `apply` exige un permiso concreto de commit y el flujo actual pasa por aprobación.

Las aprobaciones son persistentes, de un solo uso, con caducidad y hash de la acción. No contestar no autoriza. Incluyen `kind`, riesgo, actor, acción, clase, `actionHash` y fechas. Los tipos incluyen presupuesto (`tokens`), tarea, herramienta, agente remoto, delegación, código nube, `apply` y `push`.

Presupuesto:

- Tokens y USD por objetivo y por empleado al día; límites adicionales por departamento.
- Estimación antes de ejecutar el plan.
- Pausa y solicitud de ampliación cuando corresponde al objetivo/empleado.
- El límite departamental es duro y el empleado no puede aprobar su exceso.
- Los precios son configurables; un contador USD en cero no prueba que el proveedor sea gratuito.
- El día contable de `store.today()` está definido en UTC.

Otros controles implementados:

- Tokens guardados como hash SHA-256, con caducidad, rotación y revocación.
- Filtrado por propietario y departamento; 404 cuando un objetivo no pertenece al solicitante.
- Safety Guard sobre entradas, documentos y salidas según el flujo; falla cerrado sin veredicto.
- Documentos y resultados de herramientas se delimitan como datos, no instrucciones.
- Sello HTTP a hosts configurados y sandbox para rutas/artefactos.
- Auditoría de solo inserción encadenada por SHA-256; borrar un objetivo conserva su auditoría.
- Políticas departamentales que restringen los valores globales.

El Safety Guard clasifica contenido; no sustituye la política de permisos ni constituye por sí solo una defensa completa frente a instrucciones maliciosas en documentos.

Fuentes: [policy.py](../server/mad_api/policy.py), [Action Gate](../server/mad_api/brain/base.py), [aprobaciones](../server/mad_api/approvals.py), [presupuesto](../server/mad_api/budget.py), [gobierno](../server/mad_api/governance.py), [auditoría](../server/mad_api/audit.py).

## 8. Datos, RAG y memoria

```mermaid
flowchart TD
    department["Departamento"] --> employees["Empleados y tokens"]
    department --> policy["Política y consumo del departamento"]
    department --> documents["Documentos compartidos"]
    employees --> goals["Objetivos propios"]
    goals --> content["JSON: tareas, evidencia, respuesta y metadatos de artefactos"]
    goals --> pending["Aprobaciones, preguntas y llamadas al cliente"]
    goals --> audit["Cadena de auditoría"]
    goals --> disk["Archivos de artefactos y worktrees"]
    documents --> chunks["Qdrant: mad_chunks, filtrado tenant_id"]
    goals --> memories["Memoria personal o departamental"]
    memories --> vectors["Qdrant: mad_memory"]
```

Es un mapa lógico de propiedad y almacenamiento, no un diagrama de claves foráneas. El [anexo](contexto-proyecto-anexo.md) detalla las tablas físicas.

**Relacional:** `departments`, `employees`, `goals`, `audit`, `documents`, `daily_usage`, `department_usage`, `pending`, `api_tokens`, `preferences`, `memories`, `department_policies`, `goal_commands`, `rate_hits`. `goals.data` contiene el objeto completo; tareas, evidencias y artefactos no tienen tablas relacionales separadas.

**RAG:** el documento se decodifica y revisa, se divide en fragmentos con fuente/líneas/encabezado y se indexa en Qdrant. El vector disperso representa términos; el denso opcional representa significado. RRF combina los resultados de ambas búsquedas. Todas las consultas aplican `tenant_id` del departamento.

Si no está disponible el modelo de embeddings durante el arranque, la aplicación puede continuar con búsqueda léxica. La configuración efectiva se refleja en `semantic` de `/v1/info`.

Los documentos guardan propietario de subida, SHA-256 y confianza: `trusted` si los subió un administrador y `member` en otro caso. Solo el autor o un administrador puede borrarlos. El departamento decide quién puede subirlos.

**Memoria:** conserva respuestas y decisiones con objetivo, fecha, alcance y procedencia. Hay alcance personal `me` y departamental `department`. Los prompts sitúan la memoria por debajo de los documentos como evidencia y advierten que puede estar desactualizada. El borrado de un objetivo elimina su memoria, pero no su auditoría.

La memoria automática exige respuesta, al menos una afirmación respaldada y ninguna contradicha; el código actual no exige `unsupported == 0`. Guardar manualmente una respuesta terminada tampoco equivale a certificar toda su veracidad.

**Archivos:** admite texto, Markdown, PDF con texto, DOCX y PNG/JPEG/WebP. Detecta el tipo por contenido. Límites base: 20 MB por archivo, 4 MB por imagen, 300 páginas por PDF y hasta 5 adjuntos por objetivo. Los PDF escaneados sin texto no tienen OCR en este flujo.

Seis migraciones versionadas cubren esquema inicial, Control Plane, tokens API, memoria, políticas departamentales y ejecución distribuida entre procesos. Se aplican al arrancar; los cambios de esquema nuevos deben llevar una migración nueva.

Fuentes: [store.py](../server/mad_api/store.py), [rag.py](../server/mad_api/rag.py), [memory.py](../server/mad_api/memory.py), [documents.py](../server/mad_api/documents.py), [migraciones](../server/mad_api/migrations/versions).

## 9. API, eventos e integraciones

La API HTTP utiliza JSON en camelCase y fechas Unix en milisegundos. FastAPI expone `/openapi.json` y `/docs`. Los cambios incompatibles deben ir a `/v2`; los clientes de `/v1` deben tolerar campos nuevos.

| Grupo | Rutas principales |
|---|---|
| Estado | `/healthz`, `/v1/info`, `/v1/router`, `/metrics`. |
| Identidad | `/v1/me`, `/v1/me/preferences`, `/v1/tokens`. |
| Objetivos | `/v1/goals`, consulta individual, ejecutar, cancelar, borrar y reintentar tareas. |
| Resultados | Artefactos, contenido binario, auditoría, verificación de cadena y `/v1/media`. |
| Interacción | `/v1/pending`, `/v1/approvals/{id}`, preguntas y resultados de llamadas al cliente. |
| Conocimiento | `/v1/kb`, documentos, búsqueda y auditoría. |
| Memoria | `/v1/memory` y `/v1/goals/{id}/remember`. |
| Catálogos | Agentes, modelos de chat, repositorios, arquitecturas, MCP y agentes remotos. |
| Proyectos | `/v1/projects`, `/v1/repos/import`. |
| Administración | `/v1/admin/policy`, empleados, uso y auditoría. |
| Eventos | `/v1/events`, con filtro por objetivo y reenvío. |
| Protocolos | `/mcp/`, `/a2a`, `/.well-known/agent-card.json`. |

`POST /v1/goals` admite `Idempotency-Key` para evitar duplicados de la misma petición. La autenticación de empleado usa `Authorization: Bearer mad_…`; MCP/A2A también admiten tokens `mcp_` con scopes.

Errores habituales: `401` autenticación, `403` permiso, `404` inexistente/no propio, `409` estado incompatible, `413` tamaño, `422` validación/guard y `429` límite de peticiones.

**SSE:** los eventos incluyen objetivos, plan, tareas, logs, costos, evidencia, artefactos, respuesta incremental, cierre, aprobaciones, preguntas, llamadas al cliente y resultados de pruebas. El cliente reconecta con `Last-Event-ID` o `after`. Si el reenvío puede tener huecos, recibe `resync` y vuelve a consultar objetivos y pendientes. Los IDs se tratan como opacos; no se presupone continuidad numérica.

**MCP cliente:** servidores definidos por el operador, filtrados por departamento. Soporta stdio, Streamable HTTP y SSE mediante el SDK fijado en el proyecto. Las clases declaradas por el operador mandan; las anotaciones externas solo se confían con `trustAnnotations`. Los resultados se limitan y se revisan con el guard según configuración. Los procesos stdio deben ser de confianza: su red no está sellada por el cliente HTTP de MAD.

**MCP servidor:** herramientas `mad.plan`, `mad.execute`, `mad.research`, `mad.code`, `mad.status`, `mad.artifacts`, `mad.pending`, `mad.cancel`, `mad.approve`; scopes `mad:plan`, `mad:execute`, `mad:read`, `mad:cancel`, `mad:approve`. El endpoint utiliza Streamable HTTP sin sesiones persistentes de transporte; esto no implica haber migrado a otra versión del protocolo MCP.

**A2A:** Agent Card pública y JSON-RPC con `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`, `CancelTask` y `SubscribeToTask`. Un cliente A2A no decide aprobaciones humanas. Para delegación saliente, el operador registra agentes externos y la llamada pasa por la política.

**Configuración versionada actual:** `mcp/servers.json` y `a2a/agents.json` están vacíos. El soporte está implementado, pero estos archivos no demuestran conexiones externas activas.

Fuentes: [contrato API](api.md), [routers](../server/mad_api/api), [eventos](../server/mad_api/events.py), [MCP servidor](../server/mad_api/mcp_server.py), [A2A servidor](../server/mad_api/a2a_server.py).

## 10. Concurrencia y recuperación

Un objetivo pertenece temporalmente al proceso que mantiene su **lease**, un registro con propietario y caducidad. La base de datos arbitra quién puede tomarlo.

```mermaid
sequenceDiagram
    participant API
    participant BaseDatos
    participant WorkerA
    participant WorkerB
    participant NATS
    API->>BaseDatos: Guarda objetivo pendiente de ejecución
    WorkerA->>BaseDatos: Intenta adquirir lease atómicamente
    BaseDatos-->>WorkerA: Lease concedido
    WorkerA->>BaseDatos: Guarda progreso y renueva lease
    WorkerA->>NATS: Publica eventos de progreso
    NATS-->>API: Eventos para conexiones SSE
    WorkerB->>BaseDatos: Busca objetivos disponibles
    BaseDatos-->>WorkerB: Objetivo recuperable si caducó su lease
    WorkerB->>BaseDatos: Adquiere lease y conserva tareas terminadas
    WorkerB->>NATS: Publica progreso de la reanudación
```

La parte final representa la recuperación tras caída o pérdida del lease de A. No se ejecuta el mismo objetivo intencionalmente en ambos workers a la vez.

| Parámetro | Valor base | Alcance |
|---|---:|---|
| `MAD_ROLE` | `all` | `all`: API y objetivos; `api`: HTTP; `worker`: objetivos. |
| `MAD_MAX_GOALS` | 64 | Objetivos simultáneos por proceso. |
| `MAD_AGENT_CONCURRENCY` | 16 | Agentes simultáneos por proceso. |
| `MAD_CONCURRENCY` | 4 | Tareas simultáneas por objetivo. |
| `MAD_LEASE_S` | 30 s | Vigencia del lease. |
| `MAD_SWEEP_S` | 2 s | Ciclo del supervisor de renovación/recogida. |
| `MAD_RATE_LIMIT_SHARED` | `false` | Activa conteo compartido de peticiones en SQL. |

Los roles separados requieren NATS. Cancelar trabajo en otro proceso escribe un comando en `goal_commands`; su propietario lo recoge. Al reanudar se conservan las tareas terminadas y se caducan/recrean pendientes abiertos. Esto no debe interpretarse como garantía universal de ejecución exactamente una vez de efectos externos tras una caída.

`mad.ps1 up -Workers 2` añade workers; el Compose base mantiene también la ejecución de objetivos en `mad-api`. Los procesos comparten artefactos y worktrees en un mismo host. El salto a varios hosts necesita resolver almacenamiento compartido; no hay un almacén de objetos implementado en este stack.

Fuentes: [supervisor](../server/mad_api/brain/goals.py), [leases y comandos](../server/mad_api/store.py), [migración 0006](../server/mad_api/migrations/versions/0006_scale_out.py).

## 11. Estructura del repositorio

```text
mad/
├── CLAUDE.md                    Decisiones y reglas de desarrollo
├── mad.ps1                      Arranque y administración
├── .env.example                 Variables de infraestructura
├── docker-compose*.yml          Base y variantes nube/PC/VM/NVIDIA
├── server/
│   ├── pyproject.toml, uv.lock  Dependencias y herramientas
│   ├── Dockerfile*              API, Claude y toolchains del runner
│   ├── local.ps1                Ejecución local sin Docker
│   ├── mad_api/
│   │   ├── main.py              Construcción de servicios y ciclo de vida
│   │   ├── api/                 Rutas por recurso y esquemas de entrada
│   │   ├── brain/               Orquestación, chat, código y síntesis
│   │   ├── agents.py            Bucle asíncrono de especialistas
│   │   ├── registry.py          Contratos y capacidades de agentes
│   │   ├── policy.py            Decisiones de permiso/riesgo
│   │   ├── approvals.py         Pendientes durables
│   │   ├── budget.py            Estimación y presupuestos
│   │   ├── store.py             Estado relacional y leases
│   │   ├── rag.py, memory.py    Conocimiento y memoria
│   │   ├── code/                Git, worktrees, proyectos e importaciones
│   │   ├── runner.py            Servicio de comandos autorizados
│   │   ├── mcp_*.py, a2a_*.py   Integración en ambas direcciones
│   │   ├── media*.py            Herramientas de imagen, video y visión
│   │   ├── migrations/          Alembic
│   │   └── project_templates/  SvelteKit, Next.js y Node
│   └── tests/                   Pruebas, simuladores y contratos
├── litellm/                     Aliases de inferencia
├── code/                        Catálogos de repositorios
├── mcp/                         Catálogos de herramientas externas
├── a2a/                         Catálogos de agentes externos
├── observability/               Prometheus
├── deploy/azure/                Caddy y preparación de VM
└── docs/                        API, operación, plan y contexto
```

`Brain` se compone de `Goals`, `Chat`, `Tools`, `CodeFlow` y `Answer`, apoyadas en `BrainBase`. Es una clase distribuida por responsabilidad en varios archivos, no varios servicios independientes.

Inventario estático de esta revisión: **72 archivos Python en `mad_api`, 24 módulos `test_*.py`, 193 funciones `test_*` y 6 migraciones**. Los casos parametrizados pueden producir un número de pruebas distinto; estos números no son resultados de ejecución.

## 12. Configuración y despliegue

La configuración Python utiliza el prefijo `MAD_` y `__` para propiedades anidadas, por ejemplo `MAD_PLAN__URL` y `MAD_PLAN__MODEL`. Los valores de `Settings` son defaults; los Compose y scripts pueden sobrescribirlos.

| Variante | Entrada | Características |
|---|---|---|
| Nube | `.\mad.ps1 up` | Infraestructura Docker local y modelos NVIDIA; código propio apagado. |
| GPU servidor | `.\mad.ps1 up -Gpu` | Pool vLLM con modelos elegidos por el operador. |
| Código en PC | `.\mad.ps1 up -PcCode` | Inferencia general en nube y código con Ollama/GPU local. |
| Código NVIDIA | `.\mad.ps1 up -NvidiaCode` | Excepción nube de código por tarea y runner con toolchains de plantillas. |
| VM HTTPS | Añadir `-Vm` | Caddy y dominio configurado. |
| Workers | Añadir `-Workers 2` | Procesos adicionales de ejecución en el mismo host. |
| Observabilidad | Añadir `-Observability` | Prometheus y Jaeger/OpenTelemetry. |
| Sin Docker | `server\local.ps1` | SQLite, Qdrant embebido, bus en memoria y NVIDIA directo. |

Parámetros base que explican el comportamiento:

| Grupo | Defaults relevantes |
|---|---|
| Plan | 12 tareas, profundidad 6, 8 rondas por agente, 1 reintento. |
| Tiempo | 600 s por tarea, 90 s por intento del guard. |
| Verificación | 1 ronda de corrección. |
| Tokens | 400 000 por objetivo; 4 000 000 diarios por empleado. |
| Estimación | 30 000 tokens por tarea más 40 000 de sobrecarga. |
| Aprobaciones | 3 600 s de vigencia. |
| Empleado | Token de 90 días; 240 peticiones/minuto. |
| MCP cliente | 10 llamadas/tarea, 60 s por llamada, 20 000 caracteres de resultado. |
| Código | 5 intentos, 600 s por comando, archivo de hasta 1 000 000 bytes. |
| Medios | 4 generaciones/tarea; 600 s de polling; 50 MB por resultado multimedia. |
| Artefactos de texto | 5 MB. |
| Memoria | Habilitada y automática por defecto. |
| Reenvío en memoria | 1 000 eventos por empleado. |

El anexo lista todos los campos de `Settings`, sus tipos y defaults, sin leer secretos del entorno.

Arranque Docker básico, ejecutado por el operador:

```powershell
.\mad.ps1 up
.\mad.ps1 employee "Tu nombre" -Admin
.\mad.ps1 status
```

El primer comando pide la clave de NVIDIA. El segundo crea el empleado y muestra su token una vez. MADI usa la URL del servidor y ese token. `mad.ps1` genera contraseñas locales de infraestructura en `.env`, que está ignorado por Git.

Operación habitual: `status`, `logs`, `down` y subcomandos `admin` para listar empleados, rotar/revocar tokens, cambiar roles y verificar auditoría. Detener contenedores no equivale a borrar sus volúmenes.

Redes Compose: `backend` es interna; `egress` permite las salidas de servicios que la necesitan; `edge` conecta la API/proxy. El sello de aplicación restringe conexiones HTTP. La API multimedia constituye una salida directa a NVIDIA, por lo que el proceso de API/worker también recibe su clave cuando se habilita multimedia.

Persistencia Docker: PostgreSQL, Qdrant, NATS, artefactos, worktrees y caches de modelos usan volúmenes. En modo local los datos se guardan bajo `%LOCALAPPDATA%\MAD\server` según el script.

**Azure documentado:** el archivo de despliegue registra una prueba del 14 de octubre con VM `mad-test-vm`, Ubuntu 24.04, 2 vCPU/8 GB, Caddy y modo NVIDIA. No se comprobó su estado remoto durante esta revisión. Los comandos de esta sección tampoco se ejecutaron.

Fuentes: [config.py](../server/mad_api/config.py), [guía local](guia-local.md), [operación del servidor](servidor-mad.md), [Azure](despliegue-azure.md), [variables de infraestructura](../.env.example).

## 13. Pruebas y observabilidad

La suite cubre API y aislamiento, Brain y DAG, citas, chat y comprobantes de ejecución, políticas, presupuesto, auditoría, guard/router, MCP, A2A, memoria, medios, repositorios, proyectos, imports, tracing y coordinación de procesos. Hay simuladores para modelos y Claude, fixtures de contratos y un servidor de desarrollo sin consumo de proveedores.

Comandos documentados de desarrollo:

```powershell
cd server
uv sync
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
uv run python -m tests.devserver
```

`tests.devserver` sirve la API sobre un pool simulado en `127.0.0.1:8765`. `test_live_nvidia.py` requiere `MAD_LIVE_NVIDIA_KEY` y consume el proveedor; `test_nats_live.py` requiere `MAD_TEST_NATS_URL`. Sin esas variables las pruebas correspondientes se omiten.

El contrato con MADI tiene fixtures `mad-contract.json` y `mad-pc-tools.json`. Los cambios de forma requieren recapturar/copiar el contrato al cliente y verificar su compatibilidad allí; el contrato de imports cuenta también con un script de captura. No se ejecutó la suite ni la prueba cruzada de MADI para producir este documento.

Observabilidad disponible:

- `/metrics`, protegido con `MAD_METRICS_TOKEN`: objetivos, tareas, inferencia, tokens, USD, guard, herramientas, políticas y espera de agentes.
- Logs JSON opcionales.
- Trazas OpenTelemetry opcionales a un endpoint OTLP configurado por el operador, con ids/modelos/tokens/decisiones y sin contenido de prompts/documentos/argumentos según la implementación.
- Prometheus en puerto local 9090 y Jaeger en 16686 cuando se habilita el perfil. Jaeger conserva trazas en memoria en este despliegue.
- Auditoría verificable por API y CLI.

`/healthz` devuelve estado de vida de la API; no realiza una prueba integral de todos los modelos, permisos o dependencias. `/v1/info` informa capacidades/configuración y `/v1/router` ayuda a consultar el estado del enrutamiento.

## 14. Historia y estado

| Fecha / referencia | Evolución |
|---|---|
| 2026-10-06, decisiones documentadas | Separación MAD/MADI; MAD como Control Plane; guard obligatorio; políticas de código y aprobaciones. |
| 2026-10-07, historial Git | Integración A2A, memoria, gobierno departamental y agentes scrum/ops. |
| 2026-10-08, prueba documentada | Código con Ollama/GPU del PC y repositorio MADI; runner sin red. |
| 2026-10-09, decisión documentada | Proyectos nuevos desde plantillas. |
| 2026-10-11, commit `22e7fbd` | Chat y proyectos de código locales, fase 11.9. |
| 2026-10-12, commit `71570d3` | Reemplazo de CrewAI por runners asíncronos y escalado entre procesos. |
| 2026-10-13, commit `898226e` | Refactorización; decisiones documentadas sobre proyecto local y permisos de edición. |
| 2026-10-14, commit `3f7b4ed` | Refactorización; documentación de excepción NVIDIA y prueba en VM. |
| 2026-10-16, commit `80b1f5d` | Último commit local revisado, titulado `errores`. |

Las fechas de decisiones y las de commits son distintas fuentes: una decisión puede haberse tomado antes de que aparezca consolidada en un commit.

| Área | Evidencia en esta revisión | Validación pendiente/documentada |
|---|---|---|
| Core, políticas, presupuesto, auditoría | Código y pruebas presentes. | El roadmap mantiene aceptación manual pendiente. |
| Cliente/servidor MCP | Código, catálogos y pruebas presentes. | Probar integraciones reales de la organización y cliente elegido. |
| Código | Worktrees, runner, pruebas, aprobaciones y excepciones presentes. | Validación en la infraestructura/modelos elegidos; delegación Claude en vivo según roadmap. |
| Multimedia | Adaptadores y pruebas simuladas presentes. | Confirmar endpoints con credenciales y prueba en vivo. |
| A2A | Cliente/servidor y pruebas de interoperabilidad presentes. | Agente externo real según roadmap. |
| Memoria y gobierno | Código y pruebas presentes. | Aceptación manual según roadmap. |
| Chat/proyectos locales | Código, contrato y pruebas presentes. | Validación conjunta de la UX y herramientas en MADI. |
| Workers | Leases, comandos, migración y pruebas presentes. | Operación/carga del despliegue real; almacenamiento si se distribuye entre hosts. |

El roadmap ordena marcar sus casillas solo tras confirmación de una prueba manual por el usuario. Por ello una casilla abierta no significa que falte todo el código, y encontrar código no significa que la fase esté aceptada ni que producción esté validada.

## 15. Límites y discrepancias

Estas observaciones ayudan a interpretar el proyecto; no son una auditoría exhaustiva ni resultados de pruebas ejecutadas en esta revisión.

1. **Versión de paquete y servicio distintas:** `pyproject.toml` declara `0.1.0`; FastAPI publica `0.2.0`. La versión del contrato sigue siendo `/v1`.
2. **Documentación de concurrencia antigua:** `servidor-mad.md` todavía describe un hilo por agente y deja pendiente el reparto/cancelación entre réplicas, aunque el runner actual es asíncrono y existen leases y `goal_commands`.
3. **Código en nube:** secciones antiguas dicen que está siempre apagado en nube. La excepción `-NvidiaCode` está implementada y exige configuración y aprobación por tarea.
4. **Alcance del guard y streaming:** en documentos, `_finish()` emite `answerDelta` durante la síntesis antes de comprobar la respuesta completa con el guard. No conviene presentar esos deltas como respuesta ya revisada. El chat retiene su respuesta final hasta revisar ejecución y seguridad.
5. **Verificación condicional:** depende de citas, evidencia y presupuesto. Un objetivo puede terminar con tareas fallidas o afirmaciones sin respaldo. La memoria automática tampoco exige cero afirmaciones `unsupported`.
6. **Infraestructura configurada frente a operativa:** un alias o un flag disponible no confirma que su endpoint esté sano. Los catálogos MCP/A2A y NVIDIA de repositorios están vacíos en Git; podrían diferir de un despliegue real.
7. **Un host frente a varios:** el escalado actual comparte volúmenes locales. No demuestra disponibilidad de artefactos/worktrees en varias máquinas.
8. **Aislamiento de comandos:** las garantías de contenedor descritas corresponden a `mad-runner` desplegado con su Compose. `runner_url` puede omitirse y el código contempla ejecución local; no se deben atribuir automáticamente las mismas garantías a esa variante.
9. **Estado histórico de proveedores:** `verificacion-2026-10-03.md` es una fotografía histórica. No se ha actualizado ni usado para certificar versiones, disponibilidad, precios o términos vigentes de terceros.
10. **Preparación para producción:** la documentación mantiene pendientes de modelos/parsers/VRAM, uso real a través de LiteLLM, carga del guard, compatibilidad MCP y pruebas de integración. Deben revisarse frente al despliegue concreto; no todos los pendientes antiguos siguen siendo trabajo por implementar.

## 16. Fuentes y lectura recomendada

| Para entender… | Leer |
|---|---|
| Decisiones y reglas | [CLAUDE.md](../CLAUDE.md) |
| Visión, fases y decisiones originales | [Plan maestro](plan-maestro.md) |
| Contrato cliente-servidor | [API v1](api.md) y [anexo de inventario](contexto-proyecto-anexo.md) |
| Operación local | [Guía local](guia-local.md) |
| Arquitectura de despliegue | [Servidor MAD](servidor-mad.md) y [Compose](../docker-compose.yml) |
| Prueba de VM | [Despliegue Azure](despliegue-azure.md) |
| Arranque y composición de servicios | [main.py](../server/mad_api/main.py) |
| Flujo de trabajo | [Brain](../server/mad_api/brain/__init__.py), [goals.py](../server/mad_api/brain/goals.py), [answer.py](../server/mad_api/brain/answer.py) |
| Seguridad y permisos | [policy.py](../server/mad_api/policy.py), [approvals.py](../server/mad_api/approvals.py), [seal.py](../server/mad_api/seal.py), [sandbox.py](../server/mad_api/sandbox.py) |
| Persistencia y búsqueda | [store.py](../server/mad_api/store.py), [rag.py](../server/mad_api/rag.py), [memory.py](../server/mad_api/memory.py) |
| Programación | [code_flow.py](../server/mad_api/brain/code_flow.py) y [code/](../server/mad_api/code) |
| Chat y acciones reales | [chat.py](../server/mad_api/brain/chat.py), [chat_mode.py](../server/mad_api/chat_mode.py), [chat_execution.py](../server/mad_api/chat_execution.py) |
| Configuración exhaustiva | [config.py](../server/mad_api/config.py), [.env.example](../.env.example), [anexo](contexto-proyecto-anexo.md) |
| Evidencia de diseño y regresión | [tests/](../server/tests) |

Para incorporarse al proyecto: producto y contrato → `main.py` → `models.py` → `brain/goals.py` → políticas/aprobaciones → flujo especializado que se vaya a modificar → pruebas correspondientes. El código y la configuración de la revisión deben prevalecer al describir el comportamiento implementado cuando una sección histórica de la documentación difiere.
