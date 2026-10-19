# MAD + MADI 2.0: seguimiento de implementación

Actualización: 2026-10-19. Base MAD: `80b1f5dfa7f9882452bf131419fd71878bd68201`.
Fuente: `MAD_MADI_CODEX_IMPLEMENTACION.md`, entregado por el usuario. Este archivo registra
implementación y validación; no convierte la especificación completa en funciones terminadas.

## Primera entrega: capacidades y equipos explícitos

- `GET /v1/capabilities`: contrato autenticado, versión 1. Separa implementación,
  configuración y permiso departamental. `available` no garantiza salud ni concede una
  acción: los controles de ejecución siguen aplicándose. `health: unknown` y
  `checkedAt: null` hasta disponer de una comprobación real. No consulta proveedores.
- `GET /v1/agent-templates`: catorce plantillas versionadas, derivadas de agentes registrados.
  No carga plugins, hooks ni instrucciones externas. Los roles no amplían herramientas,
  permisos, riesgo o familia de modelo. QA y reviewer analizan evidencia; no son runners.
- `POST /v1/goals`, campo opcional `team`: equipos declarados explícitamente. El servidor
  valida plantillas, política departamental, modelos configurados, repositorio, dependencias,
  ciclos, profundidad, cantidad y timeouts antes de aceptar el equipo. No permite proporcionar
  permisos, modelos, herramientas o identidad en las instancias.
- `GET /v1/goals/{id}/agent-instances`: estado y resultados persistidos; solo el propietario.
- La ejecución reutiliza el DAG, AgentRunner, tareas, presupuesto, leases, auditoría y
  aprobaciones existentes. Cada tarea fija plantilla y versión; el hash del plan incorpora
  las versiones. Un cambio incompatible de plantilla debe conservar la versión anterior o
  rechazar sus tareas pendientes, nunca reinterpretarlas silenciosamente.
- `MAD_AGENT_FACTORY_ENABLED=false` por defecto. Sin `team`, se mantiene el planificador
  anterior. Al desactivar la fábrica, se rechazan nuevos equipos y se detienen equipos al
  reanudarlos; las acciones pendientes se vuelven a validar antes y después de aprobar.
  No se promete que este flag interrumpa instantáneamente un comando ya iniciado.
- Solo un agente que edita repositorios por equipo: los worktrees actuales son por tarea y
  no propagan cambios entre tareas. Se rechazan equipos con varios escritores hasta resolverlo.
- Antes de apply, `code-reviewer` revisa el diff completo y las pruebas en una llamada separada,
  sin herramientas y usando el endpoint de código ya autorizado. Un rechazo, respuesta inválida,
  falta de presupuesto/modelo o bloqueo del guard impide aplicar. El resultado queda en
  `task.diff.review`, con versión, modelo y hash. No se envía el diff al modelo general de planificación.
  La revisión del LLM complementa las pruebas, sin sustituirlas.
- El commit de equipos fija un árbol Git inmutable, verifica hash del diff y commit base, y
  actualiza únicamente la rama de tarea aprobada si conserva la base revisada. Los cambios posteriores a la aprobación se
  rechazan. Los equipos necesitan un testCommand para aplicar código; un diff truncado no se aprueba.
  La revisión requiere un endpoint de código: una delegación exclusiva a Claude Code sin ese
  endpoint bloquea apply en equipos. El flujo anterior sin team conserva su comportamiento.
- En documentos se retiene `answerDelta` hasta el guard y el ciclo de corrección/verificación.
  La forma SSE sigue igual, pero el texto llega junto al final. La memoria automática excluye
  respuestas con afirmaciones `unsupported`. `done` sigue describiendo el fin del proceso,
  no una certificación de que todo haya pasado.

## Inventario contrastado con código

| Capacidad | Evidencia existente | Diferencia pendiente |
|---|---|---|
| Registro y especialistas | `registry.py`, `agents.py` | Plantillas declarativas añadidas; skills externas pendientes |
| DAG y límites | `plan.py`, `brain/goals.py` | Equipos explícitos y selección por modelo; validación del segundo incremento pendiente |
| Persistencia y recuperación | `models.py`, `store.py`, leases del Brain | Se reutiliza JSON de objetivos; TTL por instancia pendiente |
| Programación | `brain/code_flow.py`, `code/`, pruebas Git | Revisión previa a apply añadida; propagación entre worktrees pendiente |
| Contratos y eventos | `api/`, `tests/capture_fixture.py` | Nuevas rutas aditivas; negociación integral de capacidades pendiente |
| Salud | `/healthz`, router de modelos | Readiness de infraestructura y proveedores pendiente |
| Evidencias | `execution_evidence.py`, tests, diffs, commits y aprobaciones | Instantáneas de tareas implementadas; faltan recibos específicos de PC/proveedores/despliegues |
| MADI | Tauri 2, Rust, Svelte 5, TypeScript; Windows prioritario | Catálogo, selección automática y evidencias implementados; validación funcional pendiente |
| MADI local | `pc_tools.rs`, `project_tools.rs`, `local_projects.rs` | No se acredita operador GUI completo |
| Cliente MAD | `src-tauri/src/mad.rs`, fixtures HTTP/SSE y pc_* | Contrato actualizado; producto requiere prueba manual |
| CI/CD y servicios MADI | Integraciones y paneles existentes | No equivalen al orquestador de despliegues P3 |
| Multimedia y memoria | Adaptadores y Qdrant existentes | No se probaron proveedores reales |

MADI puede funcionar independientemente. Este incremento no cambia sus modos locales de
edición ni convierte toda sesión de MADI en una sesión gestionada por MAD.

## Ejemplo reproducible por API

Configurar `MAD_AGENT_FACTORY_ENABLED=true`, un repositorio permitido y el runner habitual.
Enviar con el Bearer del empleado a `POST /v1/goals` (el nombre `inventory-api` es un ejemplo):

```json
{
  "text": "Implementa el inventario y comprueba las operaciones principales",
  "repo": "inventory-api",
  "team": [
    {"id": "design", "templateId": "architect", "title": "Definir interfaces"},
    {"id": "build", "templateId": "backend", "title": "Implementar y probar", "dependsOn": ["design"]},
    {"id": "qa", "templateId": "qa", "title": "Evaluar resultados registrados", "dependsOn": ["build"]}
  ]
}
```

`build` ejecuta pruebas → diff → guard → revisión independiente → aprobación apply → commit de tarea.
QA recibe los resultados reales de las pruebas y del diff como datos. En este incremento
QA ocurre después de cerrar la tarea de código; `code-reviewer` hace la revisión previa a apply.
El push conserva la aprobación crítica existente si el operador lo habilitó para ese repo.
No se crea un repositorio externo ni se despliega nada mediante esta petición.

## Seguimiento

Estados: `IMPLEMENTED` = cambio con pruebas automatizadas; `PARTIAL` = parte del alcance;
`PENDING` = sin completar. Ninguna fase completa está declarada DONE. La prueba manual sigue
siendo necesaria según `CLAUDE.md`.

| ID | Alcance | Estado |
|---|---|---|
| P0-01 | Inventario y contrato de capacidades | IMPLEMENTED |
| P0-02 | Contratos MADI y negociación | PARTIAL: contratos versionados y consumo MADI; falta recaptura/validación |
| P0-03 | Readiness granular | PARTIAL: sondas de dependencias y UI; integración/multimedia sin sonda y validación pendientes |
| P0-04 | ExecutionEvidence transversal | PARTIAL: tareas, checks, diffs, aprobaciones y costo; validación pendiente |
| P0-05 | Feature flags | PARTIAL: fábrica |
| P0-06 | Migraciones y compatibilidad | PARTIAL: JSON existente, sin tablas nuevas |
| P0-07 | Streaming y verificación visible | PARTIAL: retención de texto; UI pendiente |
| P1-01 | Plantillas declarativas | IMPLEMENTED |
| P1-02 | Validación de agentes | PARTIAL: TTL y presupuesto persistentes implementados; validación funcional pendiente |
| P1-03 | Planificador y demo de proyecto | PARTIAL: selección automática implementada; demos al final |
| P1-04 | Ciclo de vida y recuperación | PARTIAL: tareas y leases existentes |
| P1-05 | Supervisión independiente antes de apply | IMPLEMENTED: equipos explícitos con endpoint de código |
| P1-06 | API/UI de instancias | PARTIAL: catálogo, evidencia, cancelación/reintento MADI; validación pendiente |
| P1-07 | Skills versionadas | PENDING |
| P2-01 | Project Architect | PENDING |
| P2-02 | Equipos y coordinación de archivos | PENDING |
| P2-03 | Contexto AST/LSP | PENDING |
| P2-04 | Integración Git y PR | PARTIAL: worktrees y aprobaciones existentes |
| P2-05 | QA unitarias/integración/e2e | PARTIAL: runner existente |
| P2-06 | Auto-fix | PARTIAL: ciclo existente |
| P2-07 | Scanners de seguridad | PENDING |
| P2-08 | Entregables completos | PENDING |
| P3-01 | Modelo de entornos | PENDING |
| P3-02 | Motor de releases | PENDING |
| P3-03 | Adaptadores CI/CD y despliegue | PENDING |
| P3-04 | Generación CI/CD | PENDING |
| P3-05 | Credenciales por entorno | PENDING |
| P3-06 | Artefactos inmutables | PENDING |
| P3-07 | QA desplegado | PENDING |
| P3-08 | Producción aprobada | PENDING |
| P3-09 | Rollback | PENDING |
| P3-10 | Observabilidad de releases | PENDING |
| P3-11 | Idempotencia de despliegues | PENDING |
| P3-12 | Auditoría de releases | PENDING |
| P4-01 | Workspace MADI | PARTIAL: componentes existentes |
| P4-02 | Herramientas locales y GUI | PARTIAL: pc_* existentes |
| P4-03 | Seguridad de sesiones GUI | PENDING |
| P4-04 | Automatización accesible y verificable | PENDING |
| P4-05 | Terminal controlada | PARTIAL: herramientas existentes |
| P4-06 | Control remoto | PENDING |
| P4-07 | UX de agentes | PENDING |
| P4-08 | Voz | PENDING |
| P4-09 | Proveedores por SO | PENDING |
| P5-01 | Browser research | PENDING |
| P5-02 | Fuentes y contradicciones | PENDING |
| P5-03 | Inyección web | PENDING |
| P5-04 | Memoria por proyecto | PENDING |
| P5-05 | Calidad de memoria | PARTIAL: exclusión automática de unsupported |
| P5-06 | Recuperación y ranking | PENDING |
| P5-07 | Memoria estructurada opcional | PENDING |
| P5-08 | OCR y formatos adicionales | PENDING |
| P5-09 | Agente documental ampliado | PENDING |
| P5-10 | Eliminación de derivados | PENDING |
| P6-01 | Salud multimedia | PENDING |
| P6-02 | ComfyUI | PENDING |
| P6-03 | Generación y edición | PARTIAL: adaptadores existentes |
| P6-04 | Galería e historial | PARTIAL: componentes existentes |
| P6-05 | Validación de archivos multimedia | PARTIAL: validaciones existentes |
| P6-06 | Assets en proyectos | PENDING |
| ECC-01 | Verificar origen, licencia y commit | PENDING |
| ECC-02 | Adaptar skills aprobadas después de P1-07 | PENDING |
| ECC-03 | Validar hooks y auditar versiones | PENDING |

## Validación y límites de la evidencia

- MAD antes de cambios: 218 pasan, 6 omitidas y 1 fallo del timeout bajo el sandbox de esta
  sesión. La misma prueba de procesos hijos pasa sin el sandbox: no se modificó el runner.
  `ruff check` y `ruff format --check` pasan sobre `mad_api tests` en la línea base.
- MADI antes de cambios: 606 pruebas frontend pasan. El stack y las herramientas locales
  se inspeccionaron; esto no es una auditoría exhaustiva de seguridad del escritorio.
- Demo automatizada: `test_approved_team_runs_real_tests_and_requires_apply` usa Git,
  archivos, comandos pytest y commits reales en directorios temporales. Los modelos y
  agentes están simulados. Prueba fallo inicial, reparación, pruebas verdes, diff, aprobación,
  revocación y persistencia. No acredita calidad de un modelo real ni aislamiento Docker.
- Suite completa MAD: **248 pruebas correctas, 6 omitidas**, 119,91 s. Las omitidas requieren
  recursos/servicios opt-in; no se habilitaron proveedores reales.
- Después de fijar también la rama del commit: comprobación adicional de `test_code_agent.py`
  **32 pruebas correctas**, 57,94 s, incluido cambio de rama, archivo binario y base del commit.
- `ruff check mad_api tests --no-cache`: correcto. `ruff format --check mad_api tests --no-cache`:
  108 archivos con formato correcto.
- MADI con el contrato actualizado: **606 pruebas correctas**, 89 archivos; `npm.cmd run check`:
  cero errores y cero advertencias. Vite emitió un aviso previo sobre futura carga nativa de configuración.
- `cargo test -p madi live_mad --offline -- --ignored`: **1 prueba correcta** contra MAD local,
  con modelos simulados. El servidor temporal se cerró al terminar.
- Contrato recapturado mediante `tests.capture_fixture`, 32 eventos; las copias MAD/MADI
  tienen el mismo SHA-256. No se cambió la UI ni se hizo una prueba manual de escritorio.

En este entorno Windows existe `.venv`; `uv run` inicialmente no pudo escribir su caché.
Para ejecutar sin cambiar dependencias, desde `server`:

```powershell
New-Item -ItemType Directory -Path .test-runs -Force
# Elegir un subdirectorio nuevo por ejecución: pytest elimina el basetemp que se le indica.
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp=.test-runs/run-NEW
.\.venv\Scripts\ruff.exe check mad_api tests --no-cache
.\.venv\Scripts\ruff.exe format --check mad_api tests --no-cache
```

## Compatibilidad, migración y reversión

No hay tablas ni migración Alembic nuevas: `Goal.team` y la plantilla/version de `Task`
se guardan en el JSON existente. Objetivos antiguos reciben valores vacíos por defecto.
Las respuestas HTTP/SSE solo incorporan campos; los contratos se vuelven a capturar y se
copian a MADI. La retención de answerDelta aumenta el tiempo hasta mostrar texto en documentos.

Para deshabilitar la capacidad, poner `MAD_AGENT_FACTORY_ENABLED=false` en todos los procesos.
Antes de volver a una versión anterior de MAD, cancelar/finalizar los equipos y sus aprobaciones:
una versión anterior ignora metadatos nuevos y no debe retomar tareas de plantillas como tareas
genéricas. No hay cambios de infraestructura, secretos, proveedor, despliegue o repositorios externos.

## Archivos del incremento

En MAD: nuevos `server/mad_api/agent_factory.py`, `server/mad_api/capabilities.py`,
`server/tests/test_agent_factory.py` y este roadmap. Integración en `api/{catalog,goals,schemas}.py`,
`brain/{goals,base,code_flow,answer}.py`, `code/repos.py`, `models.py` y `config.py`.
Pruebas ampliadas en `test_api.py`, `test_brain.py`, `test_memory.py` y `test_code_agent.py`;
captura en `tests/capture_fixture.py` y `tests/mad-contract.json`.
Configuración/documentación: `.env.example`, `.gitignore`, `CLAUDE.md`, `docs/api.md`.
En MADI: `src/panels/mad/model/mad-contract.json` y `CLAUDE.md`.
Ambos repositorios están en la rama local `feature/mad-madi-autonomy`; los cambios quedan
sin commit para revisión. Los dos archivos `docs/contexto-proyecto*.md` ya estaban sin seguimiento
antes de empezar y no se modificaron.

## Segundo incremento: implementación, con pruebas y demos pospuestas

Por indicación del usuario, se prioriza implementación y se dejan pruebas/demos para el final.
El código de este incremento no se declara DONE ni hereda las pruebas del incremento anterior.

- Selección automática de equipo por objetivo (`teamMode: auto`), JSON estricto, catálogo
  permitido, reparación acotada y persistencia del equipo antes de ejecutarlo.
- Instantánea `ExecutionEvidence` autenticada y paginada: resultados registrados, entorno,
  artefactos/logs, revisión, commits, aprobaciones, tokens/costo y huella de contenido.
- Persistencia de errores del runner como comprobaciones fallidas.
- MADI negocia contratos, ofrece selección automática y catálogo, muestra evidencias y permite
  cancelar/reintentar tareas mediante el cliente Rust. Las respuestas tardías de evidencia
  se descartan al cambiar de objetivo o conexión. Se mantienen las aprobaciones existentes.
- Sin tablas SQL nuevas: `teamMode` y `executionEnvironment` viven en JSON existente, con
  valores predeterminados compatibles para objetivos anteriores. La evidencia se deriva de
  registros existentes; no duplica el historial en otra base.

Pendientes de implementación, en orden:

1. Completar estados de calidad visibles y sondas específicas de integraciones/multimedia.
2. Coordinación segura entre varios escritores de repositorio.
3. Contrato de skills aprobado y análisis/adaptación de ECC a ese contrato.
4. Evidencias específicas de acciones PC/proveedores y trabajo posterior de P2–P6.

Último bloque, reservado para validación:

- Pruebas automatizadas de selección/reparación, permisos, reinicios y presupuestos.
- Pruebas de evidencia: propietario, paginación, historial, reintentos y cambios propuestos/aplicados.
- Pruebas MADI: contratos antiguos, datos inválidos, respuestas tardías y controles por tarea.
- Recapturar contrato HTTP/SSE y sincronizar ambos fixtures.
- Demo de objetivo → equipo → proyecto → comprobaciones → revisión → aprobación.
- Prueba manual en MADI y proveedores reales cuando estén disponibles.

Comprobaciones estáticas de este incremento: Ruff sin errores en los módulos Python
modificados; Svelte/TypeScript sin errores ni advertencias; `cargo check -p madi --offline`
completado. Cargo emitió una advertencia sobre canonicalización de `C:\Users\mdavi` y
terminó correctamente. Estas comprobaciones no equivalen a pruebas funcionales ni demos.

## Tercer incremento: salud y límites por instancia

Código implementado, pendiente de validación funcional:

- `/readyz` público con estado mínimo y `/v1/readiness` autenticado con detalle. Mantiene
  separado `/healthz`; comparte caché y consultas en curso, sin inferencias ni comandos.
- Sondas de SQL, colección Qdrant, catálogos de modelos, conexión NATS y runner HTTP.
  Integraciones, multimedia y runner local sin sonda segura se informan como no verificados.
- Panel de salud en MADI, con observaciones caducadas y contrato opcional versionado.
- TTL, tokens y costo asignados a cada instancia, persistidos sin nuevas tablas SQL.
  Uso y caducidad sobreviven a reintentos/reinicios; se rechazan reintentos agotados.
- Contabilidad por ronda del ejecutor principal; comprobaciones antes de herramientas,
  aprobación, comandos y aplicación. El revisor consume la misma asignación de código.
- Caducidad de tareas activas y cierre de aprobaciones interrumpidas; límites y consumo
  visibles en las evidencias de MADI.

Limitaciones: no reserva exacta de gasto antes de la llamada; un proveedor puede facturar
una operación en curso/cancelada. No se certifica salud de integraciones sin sonda, disponibilidad
de workers remotos ni que la cancelación detenga un runner externo. Ver el contrato detallado
en `docs/api.md`.

Añadir al bloque final de validación: caché/concurrencia/timeouts de readiness; TTL durante
aprobaciones y tras reinicios; presupuesto entre rondas, revisión y reintentos; ausencia de
doble contabilidad; cierre de pendientes y actualización de UI. No se ejecutaron esas pruebas.

Comprobaciones estáticas del tercer incremento: Ruff correcto, Svelte/TypeScript sin errores
ni advertencias, `cargo check -p madi --offline` correcto (misma advertencia de canonicalización
del directorio de usuario). Demos, suites funcionales y recaptura de contratos siguen al final.
