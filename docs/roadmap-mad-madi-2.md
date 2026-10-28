# MAD + MADI 2.0: seguimiento de implementación

Actualización: 2026-10-22 (revisión y correcciones de seguridad, ver la última sección). Base de la continuación P0-02: MAD `6895fa8`; MADI `f352ae5`,
ambos en `main`. Los cambios de esta continuación están sin commit. Los incrementos anteriores
son un historial y sus referencias a ramas, pruebas o cambios sin commit describen su momento.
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
- Inicialmente solo un agente que edita repositorios por equipo. El cuarto incremento añade
  continuidad secuencial opcional, apagada por defecto y pendiente de validación funcional.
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
| Persistencia y recuperación | `models.py`, `store.py`, leases del Brain | TTL y límites persistentes implementados; validación pendiente |
| Programación | `brain/code_flow.py`, `code/`, pruebas Git | Revisión, continuidad secuencial e integración paralela limpia implementadas; falta validar el flujo completo y recuperación |
| Contratos y eventos | `api/`, `tests/capture_fixture.py` | Negociación exacta frontend/Rust y captura ampliada implementadas; fixtures históricos sincronizados, nueva recaptura y compatibilidad amplia diferidas al final |
| Salud | `/healthz`, `/readyz`, `/v1/readiness` | Readiness por proceso, sondas acotadas, fallback, diagnósticos y renovación UI implementados; validación diferida, observaciones entre procesos pendientes en P6-01 |
| Evidencias | `execution_evidence.py`, tests, diffs, commits, aprobaciones y recibos | Tareas, PC/integraciones y respuestas contabilizadas implementadas sin validar; despliegues dependen de P3 |
| MADI | Tauri 2, Rust, Svelte 5, TypeScript; Windows prioritario | Catálogo, selección automática/manual, flujos de programación/proyecto y evidencias; validación funcional pendiente |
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

Estados: `IMPLEMENTED` = cambio con pruebas automatizadas; `IMPLEMENTED_UNVALIDATED` =
implementación completada en código, con validación diferida; `PARTIAL` = parte del alcance;
`PENDING` = sin completar. Ninguna fase completa está declarada DONE. Por instrucción del
usuario, en esta continuación las pruebas, checks, compilaciones, recapturas y demos se dejan
para el final de todos los bloques. La prueba manual sigue siendo necesaria según `CLAUDE.md`.

| ID | Alcance | Estado |
|---|---|---|
| P0-01 | Inventario y contrato de capacidades | IMPLEMENTED |
| P0-02 | Contratos MADI y negociación | IMPLEMENTED_UNVALIDATED: negociación exacta/dependencias en frontend y Rust, aislamiento de fallos y conexiones, SSE testResult y captura completa preparada; matriz de compatibilidad y recaptura al final |
| P0-03 | Readiness granular | IMPLEMENTED_UNVALIDATED: sondas acotadas por endpoint, diagnósticos/duración, código en nube, invalidación de caché, cierre y UI con renovación limitada; alcance por proceso, validación al final |
| P0-04 | ExecutionEvidence transversal | IMPLEMENTED_UNVALIDATED para ejecutores existentes: tareas, PC/integraciones, proveedores y paginación consistente; recibos de despliegue ligados a P3 |
| P0-05 | Feature flags | PARTIAL: fábrica, continuidad secuencial, skills/ECC, workflows y `MAD_DEPLOY_ENABLED` (releases); el resto se añade con su función, nunca como interruptor vacío |
| P0-06 | Migraciones y compatibilidad | PARTIAL: `0008_releases` (releases, environment_locks) con downgrade; prueba que compara todas las migraciones con los modelos (`compare_metadata` sin diferencias) y revierte 0008. Falta probar en PostgreSQL |
| P0-07 | Streaming y verificación visible | PARTIAL: retención y UI de calidad implementadas; validación pendiente |
| P1-01 | Plantillas declarativas | IMPLEMENTED |
| P1-02 | Validación de agentes | PARTIAL: TTL y presupuesto persistentes implementados; validación funcional pendiente |
| P1-03 | Planificador y demo de proyecto | PARTIAL: selección automática implementada; demos al final |
| P1-04 | Ciclo de vida y recuperación | PARTIAL: límites persistentes, reintento, reanudación con worktree persistente y bloqueo sin reset si falta el worktree probados; pérdida de host/workspace y procesos externos pendientes |
| P1-05 | Supervisión independiente antes de apply | IMPLEMENTED para tareas de plantilla (equipos, workflows) con endpoint de código. Las tareas de código clásicas no tienen revisor independiente, pero desde 2026-10-22 su commit sí queda ligado al diff, base y árbol aprobados |
| P1-06 | API/UI de instancias | PARTIAL: catálogo/evidencia y cancelación/reintento; MADI valida el estado actual de la tarea seleccionada antes de habilitar controles; validación manual pendiente |
| P1-07 | Skills versionadas | PARTIAL: catálogo, ECC acotado, selección automática/manual y auditoría; ampliación y validación pendientes |
| P2-01 | Project Architect | PARTIAL: blueprint y manifiesto Git, evaluación QA de criterios ligada al commit/tree y visible en MADI; demo, captura de objetivo completo y validación externa pendientes |
| P2-02 | Equipos y coordinación de archivos | PARTIAL: escritores paralelos en worktrees separados convergen en un escritor final; inicialización/refresco de espejo Git serializado por repositorio; reintento integral probado y contrato HTTP/SSE cubierto; captura con servidor real y validación manual pendientes |
| P2-03 | Contexto AST/LSP | PARTIAL: `repo_symbols` añade outline Python AST y patrones JS/TS (flechas genéricas y funciones generadoras), ocurrencias sintácticas multi-lenguaje; parser completo, resolución semántica y LSP pendientes |
| P2-04 | Integración Git y PR | PARTIAL: commits en worktrees y push opcional por SHA con aprobación explícita; por decisión del usuario, MAD no crea PR automáticamente, que queda a cargo del operador |
| P2-05 | QA unitarias/integración/e2e | PARTIAL: runner y parsers pytest/Cargo/Jest-Vitest/Go/JUnit; cobertura Cobertura/LCOV (C6); detección de pruebas inestables en comprobaciones requeridas con política `fail`/`pass` (C15); QA funcional amplio pendiente |
| P2-06 | Auto-fix | PARTIAL: ciclo de corrección acotado por configuración, regresión tras cambios y conservación del diff si se agotan intentos; validación funcional amplia pendiente |
| P2-07 | Scanners de seguridad | PARTIAL: heurísticas AST/léxicas y auditoría OSV local; informes SARIF de escáneres del operador (Semgrep, Trivy, CodeQL…) normalizados en la evidencia y en las indicaciones al agente (C5). MAD no instala escáneres: el operador los incluye en la imagen del runner. Falta validación con escáneres reales en Docker |
| P2-08 | Entregables completos | PARTIAL: manifiesto coteja paths únicos, blob IDs/tamaños Git y snapshot; evaluación QA cubre cada criterio con referencias al árbol y comprobaciones registradas, visible en MADI; es juicio del agente, no verificación objetiva, y falta validar calidad/cobertura funcional |
| P3-01 | Modelo de entornos | PARTIAL: entornos por repositorio con `deploy`/`healthCheck`/`rollback`, aprobación (production siempre), `GET /v1/environments` y plan sin efectos; faltan actores permitidos por entorno y política de rollback de migraciones |
| P3-02 | Motor de releases | IMPLEMENTED_UNVALIDATED: `releases.py` ejecuta commit → checks → aprobación → deploy → health → rollback con comandos reales (laboratorio con repositorio y scripts reales); falta construir/publicar artefacto (P3-06) y validar con infraestructura real |
| P3-03 | Adaptadores CI/CD y despliegue | PARTIAL: adaptador genérico de comandos del operador (runner de despliegue opcional con red, `MAD_DEPLOY_RUNNER_URL`); sin adaptadores específicos GitHub Actions/GitLab/Azure DevOps/Kubernetes |
| P3-04 | Generación CI/CD | IMPLEMENTED: `GET /v1/repos/{name}/ci` genera GitHub Actions o GitLab CI con los mismos comandos, informes SARIF/JUnit/Cobertura y secretos por nombre; YAML validado y sin inyección posible. No escribe ni ejecuta el pipeline (lo revisa y sube una persona) |
| P3-05 | Credenciales por entorno | PARTIAL: variables `env:VAR` por comando resueltas en el runner, nunca vistas por MAD y enmascaradas en la salida; OIDC/Key Vault pendientes |
| P3-06 | Artefactos inmutables | IMPLEMENTED_UNVALIDATED: `buildCommand` publica una vez y reporta la referencia por digest (y SBOM opcional); la release la exige, la fija y la entrega a cada entorno en `MAD_RELEASE_ARTIFACT` (C18). Independiente del registro; sin firma ni verificación en el registro; falta probar con un registro real |
| P3-07 | QA desplegado | PARTIAL: `healthCheck` obligatorio por entorno (smoke/e2e son comandos del operador) |
| P3-08 | Producción aprobada | IMPLEMENTED: aprobación crítica siempre, de un solo uso, ligada al hash de repo, entorno, commit y comando; denegar no despliega nada ahí |
| P3-09 | Rollback | PARTIAL: automático si falla deploy/health y manual (`POST /v1/deployments/{id}/rollback`, aprobación, rollback + health, solo si es el último cambio del entorno); estrategia de migraciones de base de datos pendiente |
| P3-10 | Observabilidad de releases | PARTIAL: pasos con código de salida, duración y salida, eventos `release`, métricas Prometheus y vista en MADI (historial en vivo y detalle por paso); faltan trazas y alertas |
| P3-11 | Idempotencia de despliegues | IMPLEMENTED: `Idempotency-Key`, bloqueo por entorno entre procesos y releases nunca reanudadas tras reinicio (`interrupted`) |
| P3-12 | Auditoría de releases | IMPLEMENTED: cadena `rls-…` con solicitud, aprobaciones (hash), cada paso y resultado |
| P4-01 | Workspace MADI | PARTIAL: componentes existentes |
| P4-02 | Herramientas locales y GUI | PARTIAL: pc_* existentes |
| P4-03 | Seguridad de sesiones GUI | PARTIAL: parada de emergencia en Rust (`Ctrl+Alt+X`, botón y reanudación explícita, persiste tras reiniciar), indicador de acciones activas, llamadas de MAD denegadas mientras está activa y git del proyecto local incluido (C8); allowlist de apps y scopes por ventana pendientes |
| P4-04 | Automatización accesible y verificable | PENDING |
| P4-05 | Terminal controlada | PARTIAL: herramientas existentes |
| P4-06 | Control remoto | PENDING |
| P4-07 | UX de agentes | IMPLEMENTED_UNVALIDATED: línea de tiempo por objetivo en MADI con eje común, estado, intentos, dependencias, plantilla, tokens/costo en vivo por tarea y total, espera real de aprobaciones (pendientes y decididas), errores y cancelar/reintentar (C17); historial por intento no lo envía MAD; falta prueba manual |
| P4-08 | Voz | PENDING |
| P4-09 | Proveedores por SO | PENDING |
| P5-01 | Browser research | PARTIAL: `web_fetch` del agente research (C11): HTTPS, allowlist de dominios del operador también en redirecciones, sin JavaScript ni cookies, 1 MB/15 s, límite por tarea, apagado por defecto. Sin navegador real (Playwright/Browser Use) |
| P5-02 | Fuentes y contradicciones | IMPLEMENTED_UNVALIDATED: extractos web con URL y `retrievedAt` (C11), conflictos entre fuentes en la verificación con una reescritura que los declara (C14) y visibles en MADI con acceso a cada extracto; falta validar con modelos reales |
| P5-03 | Inyección web | PARTIAL: cada página pasa el Safety Guard y llega al agente marcada como contenido de terceros no confiable; la allowlist es la única salida a internet; evaluación con un corpus de inyecciones pendiente |
| P5-04 | Memoria por proyecto | IMPLEMENTED: cada recuerdo guarda su proyecto (`repo:<nombre>` o `local:<id>`) y caducidad opcional (`MAD_MEMORY_TTL_DAYS`); el recuerdo prioriza el proyecto del objetivo (C13) |
| P5-05 | Calidad de memoria | PARTIAL: exclusión automática de unsupported |
| P5-06 | Recuperación y ranking | PARTIAL: relevancia × recencia (vida media `MAD_MEMORY_HALF_LIFE_DAYS`) × proyecto en la memoria, con candidatos ampliados y caducados excluidos (C13); la base de conocimiento conserva su ranking híbrido sin recencia |
| P5-07 | Memoria estructurada opcional | PENDING |
| P5-08 | OCR y formatos adicionales | IMPLEMENTED_UNVALIDATED: OCR opcional de PDF escaneados y fotos de documentos (C19); XLSX como tablas Markdown por hoja, PPTX con notas por diapositiva y CSV (C21); sin prueba con Tesseract real ni con archivos de producción |
| P5-09 | Agente documental ampliado | PENDING |
| P5-10 | Eliminación de derivados | PARTIAL: borrar o reemplazar un documento revoca los recuerdos cuya respuesta lo citó (C10); política de retención configurable pendiente |
| P6-01 | Salud multimedia | PARTIAL: observaciones pasivas de invocaciones reales compartidas entre API y workers (tabla `health_observations`, la más reciente gana); sin sonda activa de generación ni prueba con proveedor real |
| P6-02 | ComfyUI | IMPLEMENTED_UNVALIDATED: adaptador opcional (`MAD_COMFYUI_ENABLED`) con workflow del operador rellenado sobre el grafo analizado, cola, historial, descarga, cancelación y timeouts; probado con un ComfyUI simulado, sin servidor real |
| P6-03 | Generación y edición | PARTIAL: adaptadores existentes |
| P6-04 | Galería e historial | IMPLEMENTED_UNVALIDATED: galería de MADI con imágenes/videos de todos los objetivos, filtros, vista ampliada con metadatos, navegación por teclado, apertura del objetivo y exportación de los bytes de MAD (C20); los videos se guardan pero no se reproducen (CSP); falta prueba manual |
| P6-05 | Validación de archivos multimedia | PARTIAL: con ComfyUI se comprueba el tipo real por bytes (PNG/JPEG/WebP), el tamaño y la integridad con Pillow; extensión según el tipo; limpieza de metadatos pendiente |
| P6-06 | Assets en proyectos | PENDING |
| ECC-01 | Verificar origen, licencia y commit | PARTIAL: fuentes fijadas y revisión de dos guías; no auditoría completa |
| ECC-02 | Adaptar skills aprobadas después de P1-07 | PARTIAL: dos adaptaciones, hashes y aprobación exacta; validación pendiente |
| ECC-03 | Validar hooks y auditar versiones | PARTIAL: hooks excluidos, referencias auditadas; conversión/evaluación pendientes |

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
- Project Architect: la evaluación estructurada verifica cobertura exacta de criterios,
  referencias de evidencia y checks ligados al árbol; MADI muestra el resultado con aviso
  explícito de que no es certificación. Pruebas focalizadas posteriores: MAD `test_project_architect.py`
  y `test_code_agent.py`, **65 correctas**; MADI `projectArchitect.test.ts`, **8 correctas**;
  `npm run check`, cero errores y advertencias. No sustituye pruebas funcionales/manuales.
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

1. Completar salud de proveedores adicionales cuando dispongan de consultas seguras.
2. Ampliar coordinación de escritores: integración paralela y resolución de conflictos.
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

## Cuarto incremento: calidad visible y continuidad de repositorio

Código implementado, pendiente de validación funcional:

- MADI separa finalización, respaldo documental, tareas fallidas/canceladas y cambios
  propuestos sin aplicar. Rechaza conteos de verificación incompletos o inválidos.
- `MAD_TEAM_WRITER_HANDOFF_ENABLED=false`: opción para traspaso secuencial o ramas de
  escritores paralelos con una tarea final que depende de todos.
- Cada worktree hereda un commit de la etapa anterior terminada. Cada nuevo diff pasa
  sus comprobaciones, guard, revisión independiente y aprobación; no hay merge automático.
- Base, escritor anterior y resultado conservado persisten en tareas y se exponen en
  instancias/evidencias y MADI. Resultado conservado no implica tarea terminada.
- Reintentos comprueban repositorio, rama y HEAD. Después de un commit conservado no se
  acepta volver a la base original. Un worktree perdido bloquea sin resetear ramas.
- Un reintento sin nuevos cambios conserva diff/revisión del commit previo y permite
  solicitar de nuevo aprobación para un push interrumpido. El push usa el SHA aprobado.
- Las solicitudes a modelos y tarjetas de delegación identifican la rama de tarea y
  su contexto heredado. Deshabilitar el flag revoca la cadena en los controles de permisos.

No hay tablas SQL nuevas ni dependencias nuevas. No se habilitó la opción en configuración
operativa ni se publicaron cambios. Los límites de coordinación siguen siendo por objetivo;
no hay PR automático, lock global ni worktrees entre varios hosts.

Checklist de implementación restante:

- [ ] Salud de proveedores adicionales y observaciones compartidas entre API/workers.
- [ ] Ampliar adaptaciones externas revisadas y workflow verificable; evaluar hooks/AgentShield sin instalación automática.
- [ ] Project Architect y entregables completos de P2.
- [ ] Endurecer y validar integración de escritores paralelos; la integración limpia y el bloqueo
  de conflictos ya están implementados, no hay resolución automática de conflictos.
- [x] Contexto AST Python de solo lectura (`repo_symbols`) con outline y búsqueda limitada de ocurrencias de identificadores.
- [ ] Resolución semántica de referencias, otros lenguajes e integración LSP.
- [x] Escáner heurístico Python local, acotado y sin ejecución ni red (`repo_security_scan`).
- [ ] Scanner dedicado aprobado, análisis de dependencias/multi-lenguaje y recibos de cobertura verificable.
- [ ] Validar recibos PC/integraciones y respuestas contabilizadas de proveedores (P0-04); agregar recibos de despliegue al implementar el motor P3.
- [ ] Bloques restantes P3–P6 de la tabla de seguimiento.

Último bloque, además de las validaciones ya registradas:

- [ ] Cadenas directas/transitivas, ciclos, DAG paralelos complejos y revocación del flag.
- [ ] Herencia tras apply aprobado y etapa sin cambios; rechazo y fallo impiden continuidad.
- [ ] Cambio de HEAD/rama/repositorio, commits creados por comandos y worktree perdido.
- [ ] Reinicio y reintento tras commit/push fallido; preservación de diff/revisión y push por SHA.
- [ ] UI de calidad, verificación inválida, commits conservados y compatibilidad con campos ausentes.
- [ ] Suites funcionales, recaptura HTTP/SSE, demos y revisión manual del flujo completo.

Comprobaciones estáticas del cuarto incremento: Ruff sin errores; Svelte/TypeScript con
cero errores y cero advertencias; `git diff --check` correcto en ambos repositorios.

## Extensión P2-02: integración paralela conservadora

- El plan permite escritores paralelos solo si un único escritor final depende de todos ellos;
  la función sigue apagada por `MAD_TEAM_WRITER_HANDOFF_ENABLED=false`.
- Cada escritor conserva worktree y commit en su rama. La tarea final espera a sus padres
  completados, exige que compartan la misma base y combina commits usando `git merge-tree`.
- Si hay conflicto, cambió un resultado padre o el worktree de integración está sucio, se
  bloquea antes de modificar las ramas de origen; no se resuelven conflictos automáticamente.
- La rama propia de integración conserva la ascendencia de todos los padres. Checks, revisión
  independiente y aprobación siguen aplicándose al cambio de la tarea integradora; no hay
  push ni merge a la rama principal implícito.
- MADI valida y muestra los IDs de tareas padre y commits integrados. Los campos nuevos son
  aditivos; clientes anteriores pueden ignorarlos.

Validación de este incremento: suite completa MAD, **288 correctas y 6 omitidas**; suite
completa MADI, **619 correctas**; Ruff y formato correctos; `npm run check`, cero errores y
advertencias. Las pruebas cubren planificación/instanciación, merge Git local limpio, conflicto
sin alterar ramas de origen y rechazo de worktree sucio. El reinicio/reintento del flujo de equipo
con merge ya persistido y la superficie HTTP/SSE se cubrieron después en los incrementos 19 y 20.
La captura real con servidor/proveedores y la revisión manual siguen pendientes; P2-02 permanece
PARTIAL. Vite emitió su aviso previo de futura carga nativa de configuración; no afectó las pruebas.

## Quinto incremento: consultas de integraciones y observación multimedia

Implementación añadida, pendiente de validación funcional:

- Ping MCP de sesiones existentes, sin ejecutar herramientas ni iniciar/reconectar procesos.
- Lectura de tarjetas A2A mediante transporte sellado, con interfaz compatible, límite de
  tamaño, concurrencia y tiempo; sin enviar tareas ni modificar el catálogo de ejecución.
- Observaciones separadas de imagen/video tras invocaciones reales. Guardan únicamente
  estado y tiempos durante cinco minutos; reiniciar las borra. No generan contenido de prueba.
- Ausencia de configuración diferenciada de falta de observación, respuesta fallida y caducidad.
- Campos aditivos de método y vigencia; caché limitada por la primera observación que caduca.
- MADI muestra método, fecha y caducidad por dependencia con etiquetas traducidas y admite
  respuestas anteriores sin campos nuevos. Rechaza fechas o métodos inválidos.

Límites: ping no demuestra ejecución de herramientas; leer una tarjeta no verifica el RPC;
una respuesta multimedia observada no certifica calidad ni revisión del guard. Los resultados
multimedia no se comparten entre procesos. Sin invocaciones recientes permanecen sin verificar.
El contrato de skills versionadas de P1-07 se desarrolla en el sexto incremento.

Añadir al bloque final de pruebas/demos:

- [ ] MCP: ping correcto, timeout, sesión reemplazada/cerrada, catálogo vacío y concurrencia.
- [ ] A2A: tarjeta válida/inválida/grande, timeout, transporte sellado y ausencia de tareas remotas.
- [ ] Multimedia: éxito, rechazo, error, base64 inválido/vacío, cancelación y caducidad independiente.
- [ ] Caché: concurrencia y expiración del informe antes de una observación próxima a caducar.
- [ ] MADI: contratos antiguos, fechas/métodos inválidos y caducidad del informe y de cada fila.

Comprobaciones estáticas del quinto incremento: Ruff correcto en `mad_api`, archivos Python
modificados con formato correcto; Svelte/TypeScript con cero errores y cero advertencias;
`git diff --check` correcto en ambos repositorios. No se llamaron proveedores reales ni se
ejecutaron suites funcionales, demos o recaptura de contratos.

## Sexto incremento: contrato de skills versionadas

Implementación añadida, pendiente de validación funcional:

- Catálogo cerrado de tres guías originales de arquitectura, implementación y revisión de
  evidencia. Manifiestos inmutables con versión, procedencia declarada, requisitos y SHA-256.
- Feature flag apagado y allowlist vacía por defecto; no se habilitó configuración operativa.
- Endpoint autenticado `/v1/skills` y negociación `contracts.agentSkills: 1`.
- Selección manual por API y opcional por el planificador automático. Máximo tres referencias
  exactas por tarea; validación de integridad, plantilla, herramientas, permisos y repositorio.
- Persistencia en el JSON de tarea, inclusión en hash del plan, auditoría al empezar y
  evidencia por tarea. Revocación y cambios de contenido bloquean en controles existentes.
- Guías como contexto de referencia; no ejecutan archivos ni amplían herramientas o permisos.
- Catálogo visible en MADI y referencias fijadas en evidencias, mediante operación Rust
  cerrada. Se mantienen contratos anteriores y se descartan respuestas de conexiones pasadas.

Límites: `sourceRevision` es etiqueta de catálogo, no commit; el hash no es una firma ni prueba
de seguimiento de instrucciones. No hay importador externo, hooks ni ECC instalado; falta
revisión de origen/licencias y mecanismo de aprobación de contenido externo. MADI todavía
no dispone de editor para asignar skills manualmente por miembro; sí consume el equipo automático.
El siguiente paso es revisar la procedencia y el contrato de adaptación de skills externas/ECC.

Ese paso se desarrolla en el séptimo incremento; el catálogo general de terceros sigue pendiente.

Reservado para el último bloque de validación:

- [ ] Referencias alteradas, duplicadas, desconocidas, incompatibles y requisitos ausentes.
- [ ] Flags/allowlist, revocación durante aprobaciones y recuperación tras cambios de manifiesto.
- [ ] Hashes del plan con/sin skills, persistencia, auditoría y aislamiento por propietario.
- [ ] Selección automática y reparación de referencias inválidas sin ampliar privilegios.
- [ ] MADI: catálogo malformado, conexión cambiada, campos ausentes y referencias en evidencias.
- [ ] Recaptura de contratos, suites funcionales y demo completa al final.

Comprobaciones estáticas: Ruff correcto en `mad_api`; Svelte/TypeScript sin errores ni
advertencias; `cargo check -p madi --offline` correcto (aviso previo de canonicalización del
directorio de usuario). No se ejecutaron suites funcionales ni demos ni se llamaron proveedores.

## Séptimo incremento: adaptaciones ECC con procedencia fijada

- Revisión de [fuentes y límites](ecc-review-2026-10-19.md) al commit
  `5af4395e5c52643b7f5ecc716079cd253504b354`, licencia MIT conservada y hashes de archivos.
- Dos guías adaptadas en código para `qa`, `reviewer` y `security`. No importan comandos
  de shell, instaladores, configuración Codex, hooks ni AgentShield.
- `MAD_ECC_ENABLED=false`, ruta sin configurar y lista de aprobación vacía. Cada activación
  requiere ID permitido y clave exacta de versión/hash de adaptación, además de snapshot íntegro.
- Verificación acotada de licencia/fuente en planificación y controles existentes; fallos
  bloquean solo las skills afectadas. No hay ejecución ni interpretación de archivos externos.
- Catálogo ampliado optativo mediante `includeEcc=true` y `contracts.eccSkills: 1`; los clientes
  anteriores conservan el catálogo interno. MADI muestra procedencia y huellas como texto.
- Instantánea incluida en Docker y protegida de normalización de saltos de línea por Git.

El aprendizaje con evidencias se desarrolla en el octavo incremento. Sigue pendiente el
workflow completo, evaluar AgentShield y ampliar guías revisadas. No se declara ECC completo
ni activado en operación.

Durante este incremento los repositorios se trasladaron dentro del workspace a `mad/mad`
y `mad/MADI`. Se continuó en esas rutas conservando los cambios existentes. La caché Rust
retenía rutas antiguas: se inició comprobación con salida nueva `target/relocated`.

Último bloque de validación, según lo pedido por el usuario:

- [ ] Hashes alterados, licencia ausente, archivo grande y enlaces fuera del directorio.
- [ ] Flag/listas vacías, claves de otro hash/versión, revocación y reinicios.
- [ ] API y catálogo con/sin inclusión ECC; compatibilidad MADI y datos de procedencia inválidos.
- [ ] Pruebas de inyección y ausencia de ejecución de hooks/instaladores externos.
- [ ] Recaptura de contratos y demo de objetivo con evidencia, revisión y aprobación.

Comprobaciones del séptimo incremento: Ruff correcto y 78 módulos con formato correcto;
Svelte/TypeScript sin errores ni advertencias. `cargo check -p madi --offline --target-dir
target/relocated` finalizó correctamente tras reconstruir la caché con rutas actuales.
`git diff --check` correcto en ambos repositorios. Se verificaron hashes de los archivos
de procedencia y se generaron las claves de manifiesto para revisión, sin activar ECC.
No se ejecutaron pruebas funcionales, demos, hooks, instaladores ni generación de proveedores.

## Octavo incremento: requisitos de aprendizaje y revocación de recuerdos

Implementación añadida, pendiente de validación funcional:

- La verificación se liga al SHA-256 de la respuesta exacta. Una corrección, un nuevo
  intento de verificación o un reintento de tarea invalidan la verificación anterior.
- `learning.py` deriva una decisión con motivos y huellas del objetivo y de la decisión.
  Exige respuesta verificada, tareas previstas terminadas sin error y fuentes conocidas
  en cada afirmación. Una verificación apoyada en otros recuerdos no habilita aprendizaje.
- Para código exige comprobaciones del controlador sobre el árbol final, revisión
  independiente del mismo diff y commit conservado. Los comandos de equipos registran
  el árbol antes/después de ejecutar; cambios durante las comprobaciones impiden apply.
  El código sin repositorio o sin revisión no habilita aprendizaje automático.
- La memoria automática usa esa decisión. Guardar manualmente sigue disponible como
  decisión del usuario, claramente distinguida de una respuesta verificada. Ninguna
  memoria activa reglas, herramientas, permisos ni instrucciones.
- Migración nueva `0007_memory_provenance`: procedencia JSON, identidad única del documento
  indexado y revocación. La búsqueda exige un registro vigente, objetivo existente y
  huella coincidente. Recuerdos históricos sin metadatos solo se recuperan si el objetivo
  sigue finalizado y no se actualizó después de guardarlos; se etiquetan como históricos.
- Olvidar revoca primero en SQL y audita la revocación. Si falla Qdrant, el recuerdo sigue
  excluido de búsquedas y conserva su fila para reintentar la limpieza. Un documento huérfano
  de una indexación fallida tampoco es recuperable; su eliminación física requiere limpieza.
- `/v1/info.contracts.verifiedLearning: 1` anuncia `learning` en execution-evidence.
  MADI muestra elegibilidad, motivos y huella. No confunde elegibilidad con memoria guardada.
  `/v1/memory` añade `kind` (`manual`, `verified`, `legacy`) y `revoked`.

Alcance: es una evaluación de registros históricos, no una prueba criptográfica de corrección.
No vuelve a consultar fuentes externas ni detecta cambios del documento original fuera del
objetivo conservado. La retirada no borra fragmentos ya entregados a una ejecución anterior.
Los índices pueden devolver menos resultados al filtrar recuerdos invalidados. No se hizo
backfill de procedencia ni se aplicó la migración a una base operativa.

Pendientes de implementación siguientes:

- Preset `coding_workflow`: se implementa como `coding-v1` en el noveno incremento.
  Sigue pendiente su validación funcional; no acredita desarrollo guiado por pruebas.
- [ ] Ampliar adaptaciones ECC revisadas y evaluar AgentShield sin instalación automática.
- Selección manual de skills por miembro implementada en el décimo incremento; validación pendiente.
- [ ] Integración de escritores paralelos.

Validación acumulada para el último bloque, por instrucción del usuario:

- [ ] Migración 0006→0007 y reversión en SQLite/PostgreSQL, conservando recuerdos anteriores.
- [ ] Corrección sin citas, segundo verificador fallido, fuentes desconocidas/memoria,
  tareas incompletas, código sin commit/revisión y comprobaciones de otro árbol/intento.
- [ ] Revocación con Qdrant caído, indexación parcial, objetivos borrados/reintentados,
  aislamiento por empleado/departamento y decisiones manuales.
- [ ] Contratos nuevos/anteriores, respuestas obsoletas y estados de aprendizaje en MADI.
- [ ] Recaptura de fixtures, suites funcionales y demo integral.

Comprobaciones estáticas: Ruff correcto (80 módulos con formato correcto);
Svelte/TypeScript sin errores ni advertencias. No se ejecutaron pruebas funcionales,
demos ni inferencias, y no se activaron capacidades ni se desplegaron cambios.

## Noveno incremento: flujo de programación sobre el ejecutor existente

Implementación añadida, pendiente de validación funcional:

- `POST /v1/goals` acepta `workflow: "coding-v1"`, sin equipo explícito ni `teamMode: auto`.
  Solo funciona en modo documentos y con repositorio del servidor autorizado al departamento.
  `MAD_CODING_WORKFLOW_ENABLED=false` y la fábrica deshabilitada por defecto impiden activarlo
  accidentalmente. Requiere al menos tres tareas/profundidad, comando de pruebas y modelo de
  código para revisión independiente; la delegación por sí sola no basta.
- Preset versionado en `coding_workflow.py`: `design` (architect) → `implementation`
  (backend/code) → `assessment` (qa). Se compila con el DAG existente y un solo escritor,
  sin exigir continuidad entre escritores. El identificador del flujo entra en el hash del
  plan. Reiniciar/reintentar revalida flags, repositorio, plantillas y equipo fijado.
- Dentro del escritor: comprobación inicial en el worktree → implementación y ciclo de
  correcciones → guard y revisión independiente → repetir testCommand y verify sobre el
  árbol revisado → aprobación apply y commit → push con aprobación cuando corresponda.
  La comprobación inicial mide el estado existente; un fallo del test puede orientar la
  corrección, pero un error del runner o un árbol modificado por ese comando bloquean.
- La verificación final registra fase `workflow verification`, exige el mismo árbol y HEAD
  antes/después y permanece bajo los límites existentes de instancia y comandos. Sus fallos
  impiden apply. No se añade una vía de ejecución, herramientas, permisos ni dependencias.
- Si se usa Claude Code y la revisión necesita el modelo de nube, MAD solicita también la
  aprobación cloudCode específica. Rechazarla impide ejecutar el flujo completo. El revisor
  sigue siendo una llamada separada sin herramientas al modelo de código autorizado.
- `workflowSteps` en tareas/evidencias registra etapa, estado, fecha y `reused`. Un reintento
  limpia los estados de etapa del intento anterior; conserva historial de comandos y auditoría.
  Cuando no hay cambios, revisión/apply se marcan omitidos. Un commit retenido conserva su
  revisión ligada al mismo diff/árbol, marcada como reutilizada, y vuelve a verificar antes
  de cualquier push pendiente. El push sigue apuntando al SHA aprobado.
- La evaluación QA y la síntesis mantienen sus verificaciones existentes. La memoria sigue
  condicionada a `learning.eligible`, fuentes y configuración: acabar el flujo no implica
  guardar aprendizaje. No se crean citas documentales para representar comprobaciones de código.
- `contracts.codingWorkflow: 1`, capacidad `codingWorkflow` y disponibilidad por repositorio.
  MADI ofrece una selección excluyente respecto al equipo automático, exige un repositorio
  compatible del servidor y muestra etapas/evidencia reutilizada. `SubmitCodingWorkflow`
  es una operación nativa cerrada; no importa carpetas locales para satisfacer esa selección.

Alcance: este preset reutiliza las pruebas configuradas como línea de base y solicita pruebas
significativas al implementador. No demuestra el ciclo rojo/verde de TDD ni sustituye la
revisión humana. Usa la plantilla genérica backend/code; el editor manual de especialidades
y skills se incorpora por separado en el décimo incremento. No se habilitó el flag ni se
ejecutó un objetivo real.

Validación acumulada para el último bloque:

- [ ] Flags apagados/revocados, scopes, repositorio sin tests, modelo revisor ausente,
  equipos incompatibles y plan alterado al reiniciar.
- [ ] Baseline correcto/fallido/error de runner, comandos que cambian el árbol,
  rechazo de revisión, fallo final, denegación apply/cloudCode y caducidad/presupuesto.
- [ ] Sin cambios, commit retenido, revisión reutilizada, nuevo intento y recuperación;
  push exclusivamente del SHA aprobado y sin confundir comprobación inicial con éxito.
- [ ] Compatibilidad HTTP/SSE y MADI, selector de repositorios, respuestas obsoletas,
  etiquetas de etapas y recaptura de fixtures.
- [ ] Suites funcionales y demo integral, junto con los pendientes de incrementos anteriores.

Comprobaciones estáticas realizadas: Ruff y formato de 81 módulos; Svelte/TypeScript sin
errores ni advertencias; `cargo check -p madi --offline --target-dir target/relocated`
correcto (aviso existente de canonicalización del directorio de usuario).
No se ejecutaron pruebas funcionales ni demos, ni comandos de pruebas de repositorios.

## Décimo incremento — 2026-10-20: equipo manual con skills fijadas

Implementación añadida, pendiente de validación funcional:

- `contracts.manualTeams: 1` anuncia `GET /v1/team-options?repo=...`: catálogo autenticado,
  acotado al departamento y repositorio seleccionado. Consulta plantillas, skills internas/ECC,
  límite de miembros y continuidad de escritores juntos. Un repositorio ajeno devuelve 404.
  Consultar el catálogo no ejecuta agentes ni activa skills.
- MADI permite definir especialidad, título e instrucciones por miembro y elegir hasta tres
  skills disponibles. Guarda referencias ID/versión/SHA-256, no archivos ni instrucciones
  ejecutables. Cambiar de especialidad o actualizar el catálogo no sustituye las referencias
  seleccionadas: una incompatibilidad o hash nuevo impide enviar hasta corregir el borrador.
- Los miembros forman una secuencia en el orden visible, con dependencias calculadas al enviar.
  Se limita su número al mínimo de maxTasks/maxDepth. Sin writerHandoff se admite un solo
  escritor; con el flag los escritores siguen la cadena existente de commits aprobados.
- El editor es excluyente con selección automática y `coding-v1`. Trabaja sin repositorio
  o con uno del servidor; no importa una carpeta local implícitamente. La consulta de catálogo
  cambia al elegir repositorio y descarta respuestas obsoletas; reconectar invalida el catálogo
  y conserva el borrador y sus referencias para nueva validación.
- MVVM: reglas y compilación de secuencia en `model/team.ts`, estado/consultas en
  `MadTeamViewModel`, presentación en `MadTeamEditor`. Los modelos externos se muestran como
  texto. El usuario conserva el borrador si MAD rechaza el envío.
- Rust solo admite las operaciones cerradas `TeamOptions` y `SubmitManualTeam`, limita tamaños,
  rechaza campos adicionales en miembros/referencias y valida la secuencia y hashes.
  El POST reutiliza `team` del contrato existente; MAD vuelve a compilar y validar todas las
  plantillas, límites, skills, permisos y repositorio. No cambia modelos ni herramientas.

Alcance: no es un editor de DAG arbitrario ni permite escritores paralelos. Las skills ECC
siguen requiriendo los flags, snapshots y aprobación exacta del operador. No se activaron
flags, no se aplicó la migración pendiente de memoria y no se creó un objetivo de demostración.

Validación acumulada para el último bloque:

- [ ] Catálogo por departamento/repositorio, sin repo, repositorio ajeno, proveedor de código
  de nube autorizado y errores de conexión.
- [ ] Cambio/revocación de skills, incompatibilidad al cambiar especialidad, tres referencias
  como máximo, límites de miembros/profundidad y uno/varios escritores.
- [ ] Edición y retirada de miembros, secuencia enviada, borrador tras rechazo, cambio de repo,
  reconexión y respuestas de catálogo fuera de orden.
- [ ] Campos extra, IDs/referencias inválidos y dependencias alteradas por IPC; revalidación
  del servidor y ausencia de instalación/ejecución de archivos externos.
- [x] Compatibilidad del fixture compartido y suites automatizadas; recaptura de fixtures verificada.
- [ ] Demo funcional de equipo manual y validación con proveedor externo.

Validación previa de MAD/MADI (incremento 11): MAD 273 passed/6 skipped; MADI Vitest 614 passed;
`npm run check` sin errores ni advertencias; `npm run build` correcto; Cargo workspace correcto
(MADI 258 passed/3 ignored); Ruff check y formato correctos (118 archivos). La suite MAD volvió
a pasar en los incrementos 12–13; proveedores externos y demos manuales siguen pendientes.

## Incremento 11 — 2026-10-20: Project Architect y evidencia de entrega

Implementación añadida en el árbol de trabajo y validada con pruebas automatizadas e integración
Git simulada; no validada todavía con demo de escritorio ni servicios externos:

- `contracts.projectArchitect: 1`, capacidad `projectArchitect`, y
  `projectWorkflowAvailable` por repositorio anuncian la disponibilidad separada del preset
  optativo `project-v1`. Exige repositorio autorizado y los controles/flags existentes.
- El preset fija `design → implementation → assessment`. La fase de diseño valida un
  blueprint JSON acotado: requisitos y criterios, preguntas, decisiones, modelo, API,
  hitos, riesgos y siete categorías de entregables con rutas Git relativas exactas.
  Preguntas abiertas impiden implementar hasta una aclaración aprobada por Safety Guard.
- El commit produce un manifiesto de entregables ligado al blueprint, diff, árbol y revisión.
  La comprobación garantiza presencia de archivos regulares en el árbol aprobado, no su
  contenido ni la satisfacción real de requisitos. Aprendizaje requiere además evidencia de
  checks del árbol final y revisión independiente; el flujo no despliega servicios.
- MADI envía una operación nativa cerrada, consume el reporte tipado y presenta blueprint,
  artefactos y manifiesto como texto; crear proyectos existentes no habilita implícitamente
  este workflow.
- Se añadieron pruebas unitarias de validación/evidencia en MAD y parsers de blueprint,
  manifiesto y equipo manual en MADI. Dos pruebas de integración con modelos simulados cubren
  entrega aprobada y bloqueo ante un entregable ausente. Se corrigió además la disponibilidad
  para exigir `agent_factory_enabled`, evitando anunciar un workflow que luego no puede enviarse.
- La captura de contrato incorpora `executionEvidence` y `teamOptions`; los fixtures MAD/MADI
  están sincronizados (SHA-256 `49A7B7CB4A6AA4DBC3F7A8EC341C1574BD28E500662B0F61ADD5F4E666AFE94A`).
  Esto no sustituye pruebas HTTP/SSE, IPC adversarial, demo con repositorio ni revisión manual.

Validación automatizada completada:

- [x] Esquema, rutas, evidencia, catálogo/preset, controles de disponibilidad y rechazo de recibos obsoletos.
- [x] Casos de integración de entrega aprobada y bloqueo ante entregable faltante; pruebas de rechazo ante evidencia incompleta.
- [x] Parsers/modelos MADI, reconexión sin recarga de la misma identidad y recarga al cambiarla.
- [x] Recaptura de `mad-contract.json` en MAD/MADI y suites automatizadas completas.

Comprobaciones finales: MAD 273 passed/6 skipped; MADI Vitest 614 passed;
`npm run check` sin errores ni advertencias; `npm run build` correcto (avisos no bloqueantes de
Vite/importación dinámica/tamaño de chunk); Cargo workspace correcto (MADI 258 passed/3 ignored);
Ruff check y formato correctos (118 archivos). Los escenarios manuales/externos siguen pendientes:

- [ ] Pruebas HTTP/SSE y compatibilidad amplia de contratos antiguos.
- [ ] Casos detallados de fallos del guard, reinicio/reintento y cambios de tree/diff/checks.
- [ ] IPC adversarial y validaciones de respuestas tardías y errores de envío desde MADI.
- [ ] Demo funcional de escritorio con repositorio y revisión por operador.
- [ ] Pruebas con proveedores externos/credenciales reales; las pruebas actuales son simuladas.

No se marcaron P0–P6 como terminados: este incremento estabiliza el trabajo local, pero no completa
las fases pendientes del roadmap. Los cambios permanecen sin commit.

## Incremento 12 — 2026-10-20: contexto estructural AST para repositorios

- El agente de código dispone de `repo_symbols`, herramienta de solo lectura que muestra
  clases, funciones y métodos Python con ubicación y firma. Acepta archivo o directorio, omite
  dependencias/cachés excluidas por las herramientas del worktree y limita el número/tamaño
  de archivos analizados.
- El análisis usa el parser `ast` de Python; no ejecuta el código ni carga módulos. Informa
  errores de sintaxis por archivo, conserva el alcance al worktree y no altera contenido.
- Esta primera entrega mejora la navegación, pero no es LSP: no resuelve referencias ni tipos,
  no cubre otros lenguajes y no sustituye lectura, búsqueda o pruebas.

Validación automatizada de esta entrega: suite MAD completa **273 passed/6 skipped**; pruebas
de AST/worktree, Ruff y `git diff --check` correctas. El incremento 14 añade ocurrencias
sintácticas por identificador; P2-03 permanece PARTIAL hasta añadir resolución semántica,
cobertura de lenguajes necesaria y/o integración LSP evaluada.
No se modificó MADI en este incremento; sus resultados de 614 tests Vitest y checks/build
registrados arriba corresponden a la validación previa, no se repitieron en esta ronda.

## Incremento 13 — 2026-10-20: heurísticas de seguridad estática Python

- El agente de código dispone de `repo_security_scan` para revisar un archivo Python o árbol
  dentro del worktree. Reporta hallazgos potenciales `PYSEC001`–`PYSEC005`: `shell=True` en
  subprocess, `eval`/`exec`, deserialización pickle, `yaml.load` sin Loader reconocido como
  seguro y `tempfile.mktemp`.
- El escáner es de solo lectura, sin ejecución de código del repositorio, instalaciones ni
  llamadas de red. Limita archivos, tamaño y resultados, e informa errores de análisis y
  truncamiento; el operador/agente debe revisar cada resultado contextual.
- No es un certificado: la regla puede dar falsos positivos/negativos y no cubre flujos de
  entrada, dependencias, secretos ni otros lenguajes. No sustituye un scanner dedicado aprobado.

Validación focalizada: pruebas de patrones positivos/negativos, errores de sintaxis, exclusión
de dependencias, ausencia de ejecución, límites de archivos y Ruff correctos. Suite completa
MAD: **275 passed/6 skipped**. P2-07 permanece PARTIAL con scanner dedicado, dependencias y
lenguajes adicionales pendientes. No se modificó MADI ni se habilitaron proveedores externos.

## Incremento 14 — 2026-10-20: ocurrencias AST de identificadores Python

- `repo_symbols` acepta el parámetro opcional `symbol` y reporta definiciones, usos de nombres,
  atributos e imports con ubicación, sin detectar texto en comentarios o cadenas.
- El análisis se limita al worktree y a los límites de archivos, símbolos y salida existentes.
  Los resultados son coincidencias sintácticas y no resuelven scopes, alias ni identidad semántica;
  se informa esa limitación en la respuesta y en `docs/api.md`.
- No se incorpora LSP ni soporte de otros lenguajes.

Validación de esta entrega: pruebas focalizadas del agente y Ruff correctos; suite MAD completa
**275 passed/6 skipped**; `git diff --check` correcto. P2-03 sigue PARTIAL.

## Incremento 15 — 2026-10-20: integridad del manifiesto de entregables

- `deliveryVerified` ahora exige que la huella SHA-256 del manifiesto coincida con su contenido,
  que las entradas correspondan exactamente a las categorías/rutas del blueprint, y que cada
  archivo requerido tenga recibo regular, no vacío, con blob ID Git (40/64 hex) y tamaño válido.
- Se añadieron regresiones para snapshot alterado, rutas/entradas/IDs/tamaños incompletos, y
  verificación de integración de que los recibos corresponden al blob y tamaño del commit
  aprobado. Git excluye enlaces simbólicos y directorios; un archivo vacío no satisface el
  requisito de entregable.
- Esto refuerza integridad y vínculo a árbol, no valora el contenido ni demuestra que cumpla
  los requisitos. P2-08 sigue PARTIAL: falta evaluar calidad/cobertura funcional.

Validación focalizada: 63 pruebas de Project Architect y code-agent pasaron; suite MAD completa
**281 passed/6 skipped**; Ruff, formato y `git diff --check` correctos.

## Incremento 16 — 2026-10-20: unicidad de rutas de entregables

- El blueprint ahora rechaza una misma ruta asignada a varias categorías, evitando que un único
  archivo se presente como múltiples entregables distintos.
- La validación espejo en MADI rechaza esos blueprints/manifiestos malformados.
- No valida el tipo semántico del contenido según la categoría; esa evaluación funcional sigue
  pendiente en P2-08.

Validación: MAD **281 passed/6 skipped**; MADI Project Architect 5 passed; `npm run check`
sin errores ni advertencias; Ruff, formato y `git diff --check` correctos.

## Incremento 17 — 2026-10-20: outline sintáctico JavaScript/TypeScript

- `repo_symbols` conserva el outline AST y las referencias Python, y ahora incluye archivos
  `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.mts` y `.cts` dentro de los mismos límites.
- Para JavaScript/TypeScript reporta declaraciones de clases, interfaces, enums, tipos,
  funciones y funciones flecha ligadas a `const`/`let`/`var`. Las referencias opcionales son
  coincidencias sintácticas por token y pueden incluir comentarios/cadenas.
- No instala dependencias, ejecuta código ni consulta LSP. Los patrones no implementan un parser
  completo, por lo que pueden omitir formas sintácticas; no hacen resolución semántica.

Validación: `test_file_tools_run_off_the_event_loop` cubre outline y ocurrencias de TypeScript
junto con la regresión Python; suite MAD completa **288 passed/6 skipped**, Ruff y formato
correctos. P2-03 sigue PARTIAL: faltan parser completo, más lenguajes según necesidad,
resolución semántica y/o LSP.

## Incremento 18 — 2026-10-20: modelo declarativo de entornos

- `RepoConfig` acepta configuración opcional con niveles fijos `development`, `staging` y
  `production`; los entornos no declarados permanecen deshabilitados y no cambia la configuración
  de repositorios existentes.
- La validación exige la cadena de promoción para cada nivel habilitado y aprobación obligatoria
  en production. No añade ejecución de releases, adaptadores, secretos ni operaciones de red.
- P3-01 queda PARTIAL: faltan el contrato de releases y su integración funcional. P3-02 en
  adelante permanece pendiente; este modelo no se presenta como capacidad de despliegue.

## Incremento 19 — 2026-10-20: recuperación de integración paralela

- Se añadió recuperación para una interrupción después de crear el merge commit y antes de guardar
  su evidencia. Solo reconoce el resultado cuando el worktree está limpio, la cadena de padres
  coincide con los commits registrados y cada árbol vuelve a coincidir con `merge-tree`.
- La prueba integral expuso además una carrera al crear/refrescar el espejo bare durante el primer
  uso concurrente. `Git.sync` serializa ahora las operaciones por repositorio dentro del proceso;
  el escenario se prueba sin precrear el espejo.
- Cualquier HEAD alternativo, commit añadido o cambio local se rechaza; no se reescriben las ramas
  fuente ni se recupera contenido que no corresponda a la integración verificada.
- Prueba de integración del Brain con dos escritores reales sobre worktrees temporales: simula
  interrupción tras actualizar el merge, comprueba el reintento automático, la recuperación de
  los commits registrados y la aprobación independiente de cada cambio; repetida tres veces para
  cubrir la inicialización concurrente del espejo.
- Validación tras el incremento: MAD **291 passed, 6 skipped**; Ruff y formato correctos;
  MADI `npm.cmd run check` sin errores ni advertencias.
- P2-02 continúa PARTIAL hasta recapturar con un servidor real/equipo completado y completar la
  prueba manual.

## Incremento 20 — 2026-10-20: contrato HTTP/SSE de merge receipts

- Se añadió cobertura HTTP de los endpoints de evidencia e instancias y del flujo SSE con
  reconexión por `after`, validando los campos camelCase de ascendencia de tareas y commits
  integrados.
- La prueba usa una tarea persistida con recibos sintéticos para aislar serialización y transporte;
  el merge real y su reintento se cubren por separado en la prueba integral del incremento 19.
- La prueba comprueba serialización y transporte con una tarea persistida sintética; no es una
  recaptura de un equipo paralelo real ni una prueba MADI extremo a extremo. P2-02 sigue PARTIAL
  por validación del producto y prueba manual.

## Incremento 21 — 2026-10-20: heurísticas de seguridad JavaScript/TypeScript

- `repo_security_scan` conserva las reglas AST Python y acepta archivos y árboles JavaScript/
  TypeScript dentro de los límites previos. Añade detección textual de `eval(...)` y `new Function`.
- Las reglas JS/TS pueden coincidir en comentarios y cadenas; son hallazgos potenciales, no
  análisis de flujo de datos, certificación de seguridad ni sustituto de un scanner dedicado.
- Prueba focalizada: reglas positivas, exclusión de `object.eval`, falsos positivos documentados
  en comentarios y descripción de cobertura. Suite MAD: **293 passed, 6 skipped**; Ruff, formato
  y `git diff --check` correctos. MADI `npm.cmd run check`: cero errores y advertencias.

## Incremento 22 — 2026-10-20: reintento de tareas de código fallidas

- Se añadió una regresión del ciclo completo: un intento agotado conserva los cambios en el mismo
  worktree sin commit ni aprobación; el reintento modifica ese worktree, genera un diff nuevo y
  exige una aprobación `apply` cuyo hash se verifica contra la acción y el diff nuevos.
- El reintento conserva internamente el motivo del fallo anterior para incluirlo en el prompt del
  agente; el contexto transitorio no se expone en eventos de tarea.
- La prueba confirma que el commit aprobado desciende del HEAD original del worktree y que la rama
  principal del repositorio no recibe el cambio. El push se desactiva en este caso para aislar
  explícitamente la aprobación de apply.
- Esto cubre el reintento de código en MAD, no la recuperación de procesos/host ni la validación
  funcional de la UI MADI. P1-04 continúa PARTIAL.
- Validación: MAD **294 passed, 6 skipped**; Ruff check y formato correctos; `git diff --check`
  correcto (solo avisos preexistentes de normalización CRLF en dos archivos).

## Incremento 23 — 2026-10-20: evaluación de criterios de Project Architect

- La tarea QA entrega una afirmación estructurada por criterio de aceptación, con estado,
  justificación y referencias a archivos del manifiesto o comprobaciones del intento.
- MAD rechaza criterios omitidos, repetidos o modificados, referencias fuera del commit/árbol,
  checks de otro árbol, estados `supported` sin un check aprobado y recibos obsoletos.
  La evaluación guarda snapshot ligado al blueprint, commit, árbol y checks.
- MADI valida la cobertura y referencias antes de mostrar la matriz, indica si corresponde a la
  entrega actual o es histórica y advierte que el dictamen del agente no es prueba objetiva ni
  aprobación humana.
- El alcance mejora trazabilidad, no verifica semánticamente el contenido ni garantiza que se
  satisfagan los criterios. P2-01 y P2-08 permanecen PARTIAL.
- Validación automatizada: MAD **294 passed, 6 skipped**; MADI **619 tests passed**;
  Ruff/formato y `npm.cmd run check` correctos. `git diff --check` correcto con avisos
  preexistentes de normalización CRLF en dos archivos MAD.

## Incremento 24 — 2026-10-20: apagado ordenado y reanudación de código

- `Brain.stop()` ahora espera a que el supervisor, los drivers y las tareas canceladas terminen
  su limpieza. Así las aprobaciones abiertas se cierran antes de iniciar otro runner, mientras el
  estado persistido del objetivo se conserva para reanudar.
- Se añadió una prueba de reemplazo del runner mientras una tarea de código espera apply:
  reconstruye `CodeService` y `Git` desde el mismo almacenamiento local, conserva el worktree,
  vuelve a ejecutar la tarea y solicita una aprobación nueva antes del commit. La prueba de
  failover ahora exige el cierre `cancelled` correspondiente al apagado ordenado y confirma
  que la tarea vuelve a pedir aprobación.
- Los flujos de código validan ahora estrictamente el worktree registrado. Si falta su directorio
  pero permanece la rama de tarea, MAD bloquea la reanudación y pide un plan nuevo, sin recrear
  ni resetear esa rama. Se cubre con la prueba parametrizada que elimina el worktree mientras la
  tarea espera aprobación.
- Esta prueba reutiliza base de datos y almacenamiento local dentro del proceso de test; no prueba
  pérdida de host, workspace no compartido ni terminación de procesos externos. P1-04 continúa
  PARTIAL.
- Validación tras ambos incrementos: MAD **296 passed, 6 skipped**; suites de código,
  control-plane y scale-out aprobadas; Ruff/formato correctos; `git diff --check` correcto con
  avisos preexistentes de normalización CRLF en dos archivos MAD.

## Incremento 25 — 2026-10-20: controles MADI ligados a la tarea seleccionada

- `canCancelTask` y `canRetryTask` ahora consultan la tarea vigente dentro del objetivo
  seleccionado, en vez de confiar en el estado de un objeto `Task` potencialmente obsoleto.
  Esto evita habilitar acciones para IDs ajenos o estados anteriores recibidos antes de una
  actualización del grafo.
- Prueba unitaria: permite cancelar/reintentar con el estado actual y rechaza una tarea de otro
  objetivo o un objeto obsoleto que indique un estado ya sustituido. La UI continúa usando las
  mismas operaciones de API; no cambian permisos del servidor.
- P1-06 permanece PARTIAL hasta validar manualmente los controles en la aplicación y contra MAD.
- Validación automatizada: MADI **620 tests passed**; `npm.cmd run check` sin errores ni
  advertencias. La suite completa MAD del incremento 24 fue **297 passed, 6 skipped**;
  Ruff/formato correctos.

## Incremento 26 — 2026-10-20: patrones adicionales de comandos shell en Python

- `repo_security_scan` informa `PYSEC006` para `os.system` y `PYSEC007` para `os.popen`.
  La resolución AST reconoce módulos y funciones importados con alias; las llamadas a otras
  funciones del módulo `os` no se marcan.
- Son hallazgos potenciales que requieren revisar el contexto y la fuente de los argumentos.
  El scanner sigue sin analizar flujo de datos y no es una certificación.
- Validación: MAD **297 passed, 6 skipped**; Ruff/formato correctos. `git diff --check` correcto
  con avisos preexistentes de normalización CRLF en dos archivos MAD.

## Incremento 27 — 2026-10-20: funciones flecha genéricas TS en el outline

- `repo_symbols` reconoce asignaciones de funciones flecha genéricas, incluidas formas con
  `async` y parámetros de tipo con restricciones; se mantiene como patrón por línea, no parser.
- Prueba focalizada para `<T,>` y `<T extends User>` en TypeScript. La resolución semántica,
  declaraciones multilínea complejas y otras construcciones válidas siguen fuera de alcance.

## Incremento 28 — 2026-10-20: totales de pruebas con casos omitidos

- El parser de resultados Jest/Vitest ahora toma el total entre paréntesis de Vitest cuando
  aparece; si falta, calcula `total` incluyendo pruebas omitidas. Los parsers de pytest y Cargo
  también incluyen skips/ignored. Antes algunos totales subcontaban ejecuciones con casos omitidos.
- Regresiones para Vitest, pytest y Cargo con pruebas omitidas; el estado de aprobación sigue
  dependiendo del código de salida y de fallos reportados, no del número omitido.

## Incremento 29 — 2026-10-20: fallback ante metadatos JUnit inválidos

- El parser XML JUnit rechaza atributos de conteo que no sean enteros y continúa con el parser
  de consola o el código de salida, en vez de lanzar una excepción durante la tarea.
- La regresión comprueba que un JUnit malformado no oculta un fallo reportado por consola.

## Incremento 30 — 2026-10-20: declaraciones de generadores JavaScript/TypeScript

- El outline sintáctico reconoce funciones generadoras declaradas con `function*`, también
  cuando llevan modificadores `export`/`async`.
- Prueba focalizada para un generador TypeScript exportado y asíncrono; el reconocimiento sigue
  limitado a patrones por línea y no resuelve scopes ni símbolos.

## Incremento 31 — 2026-10-20: sinks de inserción HTML JS/TS

- `repo_security_scan` añade `JSSEC003` para asignaciones a `innerHTML`/`outerHTML` y llamadas
  `insertAdjacentHTML`. Son avisos heurísticos: no comprueban fuentes de datos ni sanitización,
  y pueden coincidir dentro de comentarios o cadenas.
- La regresión cubre sinks, lecturas de propiedades, `textContent` y coincidencias en comentarios.

## Incremento 32 — 2026-10-20: inventario local de dependencias

- `repo_dependency_inventory` enumera declaraciones y versiones resueltas disponibles en
  `pyproject.toml`, `requirements*.txt`, `Pipfile`, `Pipfile.lock`, `poetry.lock`, `uv.lock`,
  `pylock.toml`, `package.json`, `package-lock.json`, `npm-shrinkwrap.json`, `Cargo.toml` y
  `Cargo.lock`, además de `yarn.lock` v1/Berry. Excluye dependencias/cachés y limita
  directorios, archivos, entradas, bytes por archivo y salida; informa errores y truncamiento.
- No consulta fuentes de advisories, no instala paquetes ni accede a la red, por lo que no
  afirma si una dependencia es vulnerable. URLs de fuentes no-registry se redactan/omiten;
  Yarn, pnpm y otros formatos no están soportados.
- Prueba con manifests/locks de los tres ecosistemas, lock npm v1/v3, requisitos no-registry,
  lock Pipenv, exclusión de `node_modules`, manifiesto inválido y ausencia de exposición de credenciales.

## Incremento 33 — 2026-10-20: totales pytest con xfail/xpass

- El parser de pytest reconoce resúmenes que contienen solo `xfailed` y suma `xfailed`/`xpassed`
  al total para que la evidencia QA no subcuente casos esperados.
- Estos estados no se etiquetan como fallos automáticamente; el código de salida sigue
  determinando pass/fail. Se añadieron pruebas para resúmenes mixtos y solo `xfailed`.

## Incremento 34 — 2026-10-20: omitidas JUnit sin contador de suite

- Si una suite JUnit no publica el atributo `skipped`, el parser cuenta los nodos `<skipped>`
  de los casos en lugar de registrar cero omitidas.
- La regresión cubre JUnit con contadores parciales; pass/fail sigue gobernado por fallos,
  errores y el código de salida.

## Incremento 35 — 2026-10-20: expansión local acotada de requirements

- El inventario sigue `-r`/`--requirement` y `-c`/`--constraint` solo a archivos relativos
  dentro del worktree. Evita rutas absolutas, URLs, escapes mediante `..`/symlinks y duplicados
  o ciclos; limita profundidad y cantidad de archivos incluidos.
- No expande índices, opciones, referencias remotas ni credenciales; informa cuándo se omiten.
- Regresión cubre subdirectorios, constraints, ciclo/duplicado y rutas fuera del worktree.

## Incremento 36 — 2026-10-20: manifests Python y lock npm adicionales

- Se amplía el inventario a `Pipfile`, `pylock.toml` y `npm-shrinkwrap.json`, además de los
  formatos ya cubiertos. Las fuentes Git/path de Pipfile se informan sin URL ni credenciales.
- La prueba verifica grupos runtime/dev, lock Python y shrinkwrap npm.

## Incremento 37 — 2026-10-20: lockfile Yarn

- Se añade lectura de `yarn.lock` v1/Berry para nombres y versiones, sin mostrar resoluciones
  remotas. No se evalúa la seguridad de esas versiones ni se contacta el registry.
- Regresión para selector scoped con varias restricciones y paquete sin scope.
- Incluye la sintaxis de metadatos/versiones de Yarn Berry, además del formato clásico v1.

## Incremento 38 — 2026-10-20: límites y validación del inventario

- Se añade regresión para el límite de archivos de requirements incluidos; se mantienen
  cubiertos los límites de profundidad, ciclos/duplicados, rutas externas y sanitización de datos.
- Validación de MAD: **301 passed, 6 skipped**; Ruff y formato correctos; `git diff --check`
  sin errores.
- P2-07 continúa PARTIAL: faltan una fuente aprobada de advisories y la evaluación de versiones
  vulnerables; el inventario no declara ni detecta vulnerabilidades.

## Incremento 39 — 2026-10-20: auditoría contra feed OSV local

- Se añade `repo_dependency_audit`, que compara versiones resueltas en lockfiles Python, npm y
  Cargo con advisories OSV locales configurados por `MAD_ADVISORY_DIR`; no hace consultas de red
  ni actualiza la fuente. Acepta JSON individual/bundle y ZIP OSV `all.zip` sin extraer sus
  entradas. Los manifests sin versiones resueltas no generan comparaciones.
- Feed y tareas analizadas quedan desacoplados: el directorio es configuración del operador y
  debe montarse de solo lectura en API y workers. Se informan errores, límites y formatos/rangos
  no compatibles; frescura y cobertura del feed siguen bajo responsabilidad del operador.
- Compose monta `./security/advisories` en solo lectura y la excluye del control de versiones;
  los datos reales no se incluyen en Git ni se actualizan automáticamente.
- Validación de MAD: **308 passed, 6 skipped**; Ruff, formato y lockfile correctos. Docker Compose
  no pudo validarse porque Docker no está instalado en este entorno.
- P2-07 permanece PARTIAL: completar análisis semántico y definir mantenimiento/retención del feed.

## Incremento 40 — 2026-10-21: snapshots OSV y remediación local

- Se descargan los ZIP oficiales PyPI, npm y crates.io al directorio ignorado
  `security/advisories`; total **259.984 advisories**, aproximadamente 247 MiB comprimidos. El
  scanner procesa los ZIP sin extraerlos ni consultar la red durante una auditoría.
- El primer escaneo real de MAD encontró versiones afectadas de Pillow, certifi y MCP. Se elevan
  los mínimos de Pillow a `13.0.0` y MCP a `1.30.0`, y se actualiza el lock de certifi a
  `2026.10.19`. El escaneo posterior comprobó 81 paquetes resueltos y **0 hallazgos potenciales**.
- El escaneo informa 1 entrada OSV sin metadatos de paquete y 47 rangos/versiones no compatibles
  para paquetes coincidentes; por ello no constituye una certificación completa. No se habilitó
  actualización automática del feed.
- P2-07 sigue PARTIAL hasta ampliar análisis estático semántico y definir/validar la operación de
  actualización del dataset.

## Incremento 41 — 2026-10-21: seguimiento de flujo y actualización explícita OSV

- `repo_security_scan` incorpora seguimiento intraprocedimental Python desde entradas comunes
  (`input`, argumentos/entorno y `request`) a evaluación dinámica, shell, SQL y rutas
  (`PYFLOW001`–`PYFLOW004`). En JS/TS añade seguimiento léxico por asignaciones simples desde
  `req`/`request`, `location`, cookies, `URLSearchParams` y `process` a ejecución, HTML y SQL
  (`JSFLOW001`–`JSFLOW004`).
- El seguimiento no es análisis completo: no cruza funciones/archivos, no modela sanitización ni
  alias complejos, y JS/TS no usa parser; cada alerta es potencial y requiere revisión.
- `python -m mad_api.code.osv_feed --destination <directorio>` descarga explícitamente los ZIP
  OSV oficiales. Limita bytes/entradas, comprueba integridad ZIP/CRC y valida las tres descargas
  antes de reemplazar snapshots. Solo conserva el snapshot actual; no hay tarea programada y la
  auditoría sigue sin red.
- Validación MAD: **312 passed, 6 skipped**; Ruff y formato correctos. Los tres ZIP actuales pasan
  validación de estructura y CRC. La auditoría real sigue con 81 paquetes, 0 hallazgos potenciales,
  1 registro sin metadatos de paquete y 47 coincidencias con rangos/versiones incompatibles. No es
  certificación completa. Docker Compose sigue sin validar por falta de Docker en el entorno.
- P2-07 permanece PARTIAL: el feed detecta y declara cobertura no evaluable; falta soporte de
  esas variantes OSV y validación en despliegue con Docker, y las reglas estáticas son deliberadamente
  acotadas. Los flujos de entrada a operaciones sensibles se siguen con AST Python y análisis léxico
  JS/TS, pero sin seguimiento interprocedimental ni modelado de sanitización.

## Continuación P0-02 — 2026-10-21: contratos y negociación

Implementación completada en código; no se ejecutaron pruebas, checks, compilaciones,
capturas, demos ni proveedores durante esta continuación.

- MAD centraliza las versiones de contratos y sus dependencias en `contracts.py`, manteniendo
  la respuesta aditiva existente de `/v1/info` y separando compatibilidad de autorización.
- MADI exige `api: 1` y versiones exactas; ignora extensiones desconocidas y mantiene el
  flujo v1 anterior cuando no se anuncian contratos. Aprendizaje depende de evidencia, ECC
  de skills y los workflows de sus contratos base.
- El descubrimiento invalida consultas anteriores y separa los fallos de plantillas de la
  disponibilidad de workflows. El envío espera a que termine la negociación y no degrada
  silenciosamente una selección automática a un objetivo genérico.
- Rust negocia las operaciones opcionales, comparte lecturas por conexión hasta 30 segundos
  y vuelve a consultar antes de enviar equipos/workflows. Cambiar configuración o token
  invalida las respuestas anteriores. Los permisos siguen comprobándose en MAD.
- Se corrige la omisión de `testResult` en el relay SSE y se comprueba el tipo de contenido
  del stream. Una sesión cancelada deja de reenviar eventos cuando observa la cancelación.
- La captura incorpora info, salud, skills/ECC, IDs de eventos y páginas de evidencia según
  contratos. Propaga errores HTTP/SSE y rechaza huecos, truncamiento o tareas duplicadas;
  el archivo anterior se conserva si la captura no se completa. No se recapturó el fixture.

Validación reservada para el final de todos los bloques:

- [ ] Matriz de servidores v1 sin contratos, actuales, versiones futuras, tipos inválidos y
  dependencias ausentes; extensiones fallidas sin afectar el flujo anterior.
- [ ] Cambios de conexión/token y respuestas fuera de orden; caché nativa y revalidación
  antes de POST; actualizar dobles HTTP para incluir negociación sin relajar las expectativas.
- [ ] SSE `testResult`, reconexión/resync, streams incompletos y errores HTTP de la captura.
- [ ] Recaptura real con devserver, sincronización de fixtures, suites MAD/MADI, checks,
  compilación y prueba manual de escritorio. Los resultados históricos no validan este código.

## Continuación P0-03 — 2026-10-21: readiness granular por proceso

Implementación completada para el informe del proceso consultado, sin ejecutar pruebas,
checks, compilaciones, capturas, demos ni proveedores durante esta continuación.

- Las sondas se crean dentro del manejo de errores y registran motivo acotado y duración
  monotónica. Los fallos no exponen URLs, tokens, nombres de host ni mensajes de excepción.
- Los catálogos de modelos se limitan a cuatro segundos totales, 1 MiB y 10.000 registros;
  se rechazan JSON y estructuras inválidas. Cada endpoint tiene un plazo independiente y
  un primario lento no oculta un fallback disponible. Se incluye `code.cloud` si está habilitado,
  consultando únicamente su catálogo, sin envío de código ni inferencia.
- El runner HTTP se consulta concurrentemente y su respuesta tiene límite de 16 KiB.
  El runner local conserva `unknown` con motivo `noSafeProbe`; no se ejecutan comandos para sondearlo.
- La caché se invalida con cambios locales de observaciones multimedia, sesiones MCP,
  conexión NATS, adaptadores y configuración de endpoints. Se comparte una consulta en curso
  y no se cancela por desconexión de un cliente. El apagado cancela las sondas asíncronas;
  un driver SQL bloqueado mantiene una sola tarea referenciada, sin prometer terminar su hilo.
- El contrato conserva versión 1 y añade `reason`, `durationMs`, `scope: process` y `processRole`.
  Ambos endpoints impiden caché de intermediarios. NATS se informa como observación de conexión,
  no como comprobación de entrega de mensajes.
- MADI muestra motivo, duración y alcance local, admite la ausencia de metadatos en servidores
  anteriores e ignora códigos de diagnóstico desconocidos. Un panel abierto renueva informes
  caducados como máximo una vez cada 30 segundos, también tras error.

Límites de alcance: este bloque no agrega un monitor de todo el clúster ni genera contenido
multimedia para comprobar proveedores. Compartir observaciones entre API/workers permanece
en P6-01; el cliente muestra el alcance del informe para no confundir disponibilidad local
con disponibilidad de todos los procesos.

Validación reservada para el final de todos los bloques:

- [ ] Catálogos vacíos, malformados y grandes; timeout con fallback saludable; código nube apagado/encendido.
- [ ] Concurrencia, caché/invalidación, cliente desconectado, cierre y consulta SQL persistente.
- [ ] MCP/A2A fallidos, NATS desconectado, runner inválido y observaciones multimedia nuevas/caducadas.
- [ ] Contratos antiguos y códigos nuevos, duración inválida, UI abierta/cerrada, reloj y respuestas obsoletas.
- [ ] Recaptura HTTP, suites MAD/MADI, checks, compilación y validación manual con servicios reales.

Siguiente bloque en orden: **P0-04 — ExecutionEvidence transversal**.

## Decisión de alcance — P2-04

- No implementar creación automática de pull requests. MAD conserva commits en ramas de tarea
  y, si está habilitado, push del SHA aprobado; el operador gestiona el PR en su forja.

## Revisión y correcciones — 2026-10-22

Rama `fix/review-2026-10-22` en ambos repositorios, sin push. Línea base antes de corregir: el
commit `a0f5dee` (motor de releases) impedía importar `mad_api` (ciclo `store` ↔ `release_engine`),
partía `PendingRow` (sin `decided_at`, `decided_by`, `answer`), usaba `metadata` reservado por
SQLAlchemy, no tenía migración ni autenticación y devolvía build/tests/escaneo/despliegues simulados
como exitosos. Se revirtió completo. En `b15adef` la suite daba 312 correctas y 6 omitidas.

Correcciones del backend, cada una con prueba de regresión:

- Commit ligado a lo aprobado en **todas** las tareas de código: hash del diff, base, árbol y rama
  (antes solo en tareas de plantilla; un cambio en el worktree durante la aprobación se commiteaba).
  La acción `apply` incluye `baseCommit` y `tree` en su hash.
- `repo_search` ya no sigue enlaces simbólicos fuera del worktree (p. ej. `/proc/self/environ`).
- `POST /v1/approvals/{id}` y `mad.approve` exigen el `actionHash` de la tarjeta y solo deciden
  aprobaciones (antes el hash era opcional por HTTP y una pregunta quedaba contestada "True").
- Volumen compartido con mad-runner: git solo corre si la configuración del repositorio y la global
  de MAD contienen las claves que MAD escribe (bloquea `filter.*`, `diff.external`, `uploadpack`,
  `sshCommand`, `include.*`…), comprueba que `remote.origin.url` no cambió, usa
  `GIT_CEILING_DIRECTORIES` para no descubrir un `.git` plantado encima y `--no-textconv` en diffs.
  Queda una ventana TOCTOU entre la comprobación y el comando; la mitigación completa es de
  infraestructura (montar `mirrors/` y `home/` de solo lectura en el runner), pendiente y sin validar
  en Docker.
- `projects.json`: mad-api solo confía en entradas selladas con HMAC; la clave vive en el volumen de
  artefactos (`.projects-key`), que el runner no monta. Al primer arranque se sellan las entradas
  existentes (confianza en el primer uso, registrada en el log).
- Un miembro ya no reemplaza el documento de otro (ni uno `trusted` de un admin) subiendo el mismo
  nombre: aplica la regla de borrado.
- Aprobar un exceso de presupuesto diario sube el techo diario del objetivo al valor mostrado en la
  tarjeta, en lugar de desactivar el límite diario. `allowOverDaily` se conserva para cargar
  objetivos antiguos pero ya no se respeta.
- Repositorios sin `departments` no son visibles para nadie (antes `["*"]` por defecto).
- `pc_open` es efecto externo (pide confirmación); el contrato `mad-pc-tools.json` se recapturó y se
  copió a MADI.
- Menores: estado guardado tras perder el lease en Project Architect, A2A no audita una respuesta
  rechazada y valida `pageToken`, `/metrics` compara el token en tiempo constante, `code-reviewer`
  no se acepta como miembro de equipo, auditoría duplicada al olvidar un recuerdo.

Revisado y **no** cambiado: pasar de `advisor` a `assistant` en `POST /v1/goals/{id}/execute` es el
flujo diseñado en `plan-maestro.md` (el empleado aprueba el plan explícitamente).

Nuevo en P3 (sin efectos): `GET /v1/environments` y `POST /v1/deployments/plan`. El plan resuelve el
commit solo en el espejo local, sin fetch, lista cadena de promoción, comprobaciones y aprobaciones,
y declara `executable: false` mientras no existan adaptadores. No se simula ningún resultado.

MADI (`fix/review-2026-10-22`): confirmación de URLs y archivos en `pc_open`, rutas privadas
ampliadas y resolución de enlaces antes de comprobarlas, ubicaciones de arranque/perfiles nunca
escribibles ni "siempre permitidas", `pc_execute` exige confirmación de la isla, `pc_run`/`pc_delete`
solo en Windows, re-preparación de acciones caducadas, carreras de `clientCall`/`refresh`, timeout de
cabeceras SSE, `Idempotency-Key` en `POST /v1/goals` y errores Rust en inglés.

Validación de esta revisión: ver el informe de la sesión; pendientes los mismos bloques manuales y
con proveedores reales de las secciones anteriores.

## Continuación en main — 2026-10-22

Trabajo directo en `main` (commits locales, sin push). Esta tabla se actualiza al cerrar cada
incremento; el detalle de cada uno va debajo.

| # | Incremento | Estado |
|---|---|---|
| C1 | Runner sin escritura sobre `mirrors/` y el HOME de git de MAD | IMPLEMENTED_UNVALIDATED: `docker compose config` correcto en las tres variantes; sin daemon Docker en este equipo |
| C2 | Motor de releases real con adaptador de comandos (P3-02, P3-07–P3-12) | IMPLEMENTED_UNVALIDATED: laboratorio automatizado con comandos reales; sin infraestructura real |
| C3 | Releases en MADI (lista, pasos, aprobaciones `deploy`) | IMPLEMENTED_UNVALIDATED: pruebas Vitest/Rust; falta prueba manual de escritorio |
| C4 | Rollback manual de releases y métricas (P3-09, P3-10) | IMPLEMENTED: pruebas de laboratorio y de métricas |
| C5 | Informes SARIF de escáneres del operador (P2-07) | IMPLEMENTED: pruebas con informes Semgrep/Trivy y ejecución real por el runner |
| C6 | Informes de cobertura Cobertura/LCOV (P2-05) | IMPLEMENTED |
| C7 | Generación de pipelines CI (P3-04) | IMPLEMENTED |
| C8 | Parada de emergencia de acciones en el PC en MADI (P4-03) | IMPLEMENTED_UNVALIDATED: pruebas Rust/Vitest; falta prueba manual de escritorio |
| C9 | Observaciones multimedia compartidas entre procesos (P6-01) | IMPLEMENTED |
| C10 | Revocar recuerdos derivados de un documento borrado o reemplazado (P5-10) | IMPLEMENTED |
| C11 | Investigación web acotada del agente research (P5-01..03) | IMPLEMENTED: pruebas con transporte simulado; sin sitios reales |
| C12 | Adaptador ComfyUI opcional para imágenes (P6-02, P6-05) | IMPLEMENTED_UNVALIDATED: ComfyUI simulado; sin servidor real |
| C13 | Memoria por proyecto y ranking por recencia (P5-04, P5-06) | IMPLEMENTED |
| C14 | Conflictos entre fuentes en la verificación (P5-02) | IMPLEMENTED |
| C15 | Pruebas inestables (flaky) en comprobaciones requeridas (P2-05) | IMPLEMENTED |
| C17 | Línea de tiempo de agentes en MADI (P4-07) | IMPLEMENTED_UNVALIDATED |
| C18 | Artefacto inmutable por digest en las releases (P3-06) | IMPLEMENTED_UNVALIDATED: laboratorio; sin registro real |
| C19 | OCR opcional de PDF escaneados e imágenes de documentos (P5-08) | IMPLEMENTED_UNVALIDATED: OCR simulado; sin Tesseract real ni build Docker |
| C20 | Galería e historial de imágenes en MADI (P6-04) | IMPLEMENTED_UNVALIDATED |
| C21 | Hojas de cálculo, presentaciones y CSV como documentos (P5-08) | IMPLEMENTED |
| C22 | Paginación de `/v1/media` y miniaturas de imágenes | IMPLEMENTED (MAD y MADI) |

### C1 — Volúmenes de git de solo lectura para mad-runner

- Nuevos volúmenes `mad-git` (`/work/mirrors`) y `mad-git-home` (`/work/home`): lectura/escritura
  en mad-api y mad-worker, **solo lectura** en mad-runner y mad-claude, también en la variante
  `nvidia-code` y `pc-code`. Cierra la ventana TOCTOU de la comprobación de configuración de git:
  el código que corre en el runner ya no puede escribir la configuración de los espejos.
- La imagen base crea `/work/mirrors` y `/work/home` con dueño `mad`, y runner/claude esperan a que
  mad-api arranque, para que los volúmenes nuevos se inicialicen con ese dueño.
- El runner sigue escribiendo solo en worktrees (`/work/tasks`) y sus HOME (`/work/homes`).
- **Migración:** al actualizar, los espejos existentes quedan en el volumen `mad-code` y mad-api
  vuelve a clonarlos en `mad-git`. Los worktrees en curso apuntan al espejo anterior: terminar o
  cancelar los objetivos de código activos antes de actualizar.
- Validación: `docker compose config` con perfiles gpu/claude, nvidiacode y pccode muestra los
  montajes esperados. No se levantaron contenedores (daemon Docker apagado).

### C2 — Releases con comandos del operador (P3)

- `releases.py`: `POST /v1/deployments` (+ `Idempotency-Key`), `GET /v1/deployments[/{id}]` y
  `POST /v1/deployments/{id}/cancel`, detrás de `MAD_DEPLOY_ENABLED=false`. Flujo: fetch y commit en
  `origin/<branch>` → worktree en el commit → `testCommand`/`verify` en el runner de código → por entorno
  de la cadena: aprobación (production siempre, crítica) → `deploy` → `healthCheck` → si falla, `rollback`.
- Comandos con `env: {"VAR": "env:NOMBRE"}`: el runner resuelve el valor, solo lo recibe ese comando y lo
  enmascara (`[secret]`) en la salida. `MAD_DEPLOY_RUNNER_URL` permite un runner aparte con red.
- Tablas `releases` y `environment_locks` (migración 0008). Un solo despliegue por entorno; una release
  sin proceso pasa a `interrupted`, libera bloqueos y no se reanuda (evita repetir efectos externos).
- `/v1/deployments/plan` y `/v1/environments` reflejan comandos configurados, flag y rama.
- Validación: `test_releases.py` (7 pruebas) con un repositorio real y scripts de deploy/health/rollback
  que escriben en una carpeta de "entornos": promoción completa con aprobaciones, health fallido con
  rollback comprobado y promoción detenida, production denegada sin despliegue, idempotencia, flag,
  commit fuera de rama, bloqueo e interrupción, y HTTP. Prueba de migraciones contra modelos. Suite MAD
  **338 correctas, 7 omitidas**; Ruff y formato correctos.
- Límites: no construye ni publica artefactos (lo hace el comando `deploy`); cancelar no corta un comando
  en curso; sin métricas Prometheus de releases; sin prueba con Kubernetes/Azure reales ni PostgreSQL.

### C4 — Rollback manual y métricas de releases

- `POST /v1/deployments/{id}/rollback` (+ `Idempotency-Key`) crea una release `kind: "rollback"` con
  `rollbackOf`: checkout del commit, aprobación si el entorno la pide (production siempre, crítica), comando
  `rollback` y `healthCheck`. Solo para una release `succeeded` que siga siendo el último cambio de su
  entorno; se vuelve a comprobar al ejecutar. Las tarjetas de aprobación llevan `operation`.
- Métricas Prometheus: `mad_releases_total{kind,state}`, `mad_release_steps_total{kind,status}` y
  `mad_release_command_seconds{kind,environment}`.
- Validación: prueba de laboratorio v1 → v2 → rollback (la carpeta vuelve a v1, health correcto, segundo
  rollback e intento sobre una release anterior rechazados) y comprobación de métricas. Suite MAD
  **339 correctas, 7 omitidas**.

### C5 — Informes SARIF de escáneres del operador

- Un comando puede declarar `sarif: "ruta/informe.sarif"`. El runner borra el informe anterior, ejecuta el
  comando y devuelve el archivo (≤5 MB, dentro del worktree). MAD lo normaliza (`code/sarif.py`):
  herramientas y versión, recuento por nivel, hasta 50 hallazgos (`ruleId`, nivel, archivo relativo, línea,
  mensaje acotado). Rutas absolutas o con `..` se reducen al nombre del archivo.
- El resumen va en `testResult.result.security` y en las indicaciones del ciclo de corrección; el código de
  salida del escáner sigue decidiendo si el comando pasa (p. ej. `semgrep --error`). Los mensajes son datos
  del escáner, nunca instrucciones.
- Validación: `test_sarif.py` (informes Semgrep y Trivy, nivel por regla, saneo de rutas, límite, entradas
  inválidas, ejecución real que escribe el informe, informe fuera del worktree rechazado). Suite MAD
  **342 correctas, 7 omitidas**; Ruff y formato correctos.
- Corrección de documentación: la nota sobre `departments` obligatorio estaba en la sección MCP de
  `servidor-mad.md`; ahora está en la de repositorios (MCP conserva `["*"]` por defecto).

### C3 — Releases en MADI

- Vista "Despliegues" visible solo si MAD anuncia `contracts.releases: 1`: entornos del departamento,
  formulario (repo, entorno, commit completo) con vista previa del plan; "Desplegar" solo se habilita con un
  plan ejecutable que corresponde exactamente al formulario. Historial en vivo por SSE (una copia antigua
  nunca reemplaza a una más nueva), detalle por paso con salida como texto plano, cancelar y rollback con
  doble confirmación solo en estados válidos.
- Tarjetas de aprobación `deploy` con repo, entorno, commit corto y operación (desplegar/revertir);
  production siempre crítica; se deciden con `actionHash`. Se rechaza una tarjeta cuyo `releaseId` no
  coincide con `goalId`.
- Rust: operaciones cerradas para entornos, plan, solicitud, lista, detalle, cancelación y rollback, con
  validación de repo/entorno/commit/id, relay de eventos `release` e `Idempotency-Key` por llamada,
  reutilizada en un reintento de red.
- Validación MADI: `npm run check` 0 errores; Vitest **651 correctas** (25 nuevas); `cargo test` 263 + 6 +
  13 + 32 correctas; clippy sin avisos. Commits MADI `b701f97`, `bbef921`. Pendiente: prueba manual de
  escritorio contra un MAD con releases habilitadas.

### C6 — Cobertura de pruebas

- Un comando puede declarar `coverage` (Cobertura XML de coverage.py, Jest/Vitest o cargo-llvm-cov, o
  LCOV). El runner devuelve el archivo y MAD guarda lo que midió la herramienta: tasa de líneas y ramas,
  totales, número de archivos y los 10 menos cubiertos (`testResult.result.coverage`), y lo resume al agente.
- Validación: `test_coverage.py` (Cobertura con totales por archivo y ramas, LCOV, rutas absolutas
  reducidas, entradas inválidas y ejecución real por el runner). Suite MAD **344 correctas, 7 omitidas**.

### C7 — Pipelines de CI generados (P3-04)

- `GET /v1/repos/{name}/ci?provider=github|gitlab` devuelve `{provider, path, content, commands, warnings}`
  con `testCommand`, `verify` y los comandos con informe SARIF; sube SARIF a GitHub code scanning y publica
  JUnit/Cobertura en GitLab; mapea las variables `env` a secretos/variables con el mismo nombre. Excluye
  deploy/health/rollback (las releases las ejecuta MAD con sus aprobaciones).
- Todos los valores se emiten como cadenas JSON (válidas en YAML): la configuración no puede inyectar claves.
  La clave `on` va entre comillas por YAML 1.1. No instala toolchains: lo advierte en `warnings`.
- Validación: `test_ci.py` (GitHub y GitLab parseados con PyYAML, sin deploys, secretos, informes,
  intento de inyección) y HTTP (departamento ajeno 404, proveedor desconocido 422). Suite MAD
  **347 correctas, 7 omitidas**; Ruff y formato correctos.

### C9 — Observaciones multimedia compartidas (P6-01)

- Al terminar una invocación real de imagen o video, el proceso guarda su observación en
  `health_observations` (migración 0009). `/v1/readiness` carga las de los demás procesos fuera del
  bucle de eventos, acotado como una sonda, y usa la más reciente; una observación antigua que llega tarde
  no reemplaza a una más nueva; las caducadas se informan `unknown`. La consulta de salud nunca llama al
  proveedor (la prueba usa un transporte que falla si se le llama).
- Validación: `test_shared_observations.py` (dos instancias que simulan dos procesos sobre la misma base,
  orden por fecha, caducidad, y `/v1/readiness` por HTTP). Migraciones contra modelos sin diferencias.
  Suite MAD **349 correctas, 7 omitidas**; Ruff y formato correctos.

### C8 — Parada de emergencia en MADI (P4-03)

- Estado de parada propiedad de Rust (`pc_stop.rs`): mientras está activa se rechaza todo salvo `pc_info`
  (preparar/ejecutar acciones, herramientas PC del chat, herramientas MCP e integraciones de MAD y el git del
  proyecto local). Al activarla se descartan las acciones preparadas y se termina `pc_run` con todo su árbol
  de procesos (también al agotar su tiempo). No deshace una escritura ya en curso ni un programa ya abierto.
- `Ctrl+Alt+X` la activa desde Rust aunque la isla no responda; la reanudación es explícita (dos clics) y el
  estado persiste tras reiniciar. La isla muestra "MADI está actuando en tu PC (n)" con "Detener todo".
- Las llamadas de MAD pendientes o nuevas se contestan como denegadas ("paused by the user"), sin prepararse.
- Validación MADI: `npm run check` 0 errores; Vitest **657 correctas**; `cargo test` 269 + 6 + 13 + 32;
  clippy sin avisos. Commits `8f4e76e`, `e523a99`, `a060174`. Pendiente: prueba manual de escritorio.

### C10 — Recuerdos derivados de documentos (P5-10)

- Al borrar un documento de la base, o al subir un contenido distinto con el mismo nombre, MAD revoca los
  recuerdos del departamento cuya respuesta verificada lo citó (o que ya no pueden mostrar sus fuentes),
  con auditoría en el objetivo y en la cadena de la base (`N memories derived from … revoked`).
- Validación: prueba unitaria (solo se revocan los que citan ese documento) y de rutas HTTP (borrar el
  documento elimina el recuerdo de `/v1/memory`). Suite MAD **350 correctas, 7 omitidas**; Ruff y formato correctos.

### C11 — Investigación web acotada (P5-01..03)

- `MAD_RESEARCH_WEB_ENABLED=false` y `MAD_RESEARCH_DOMAINS=[]` por defecto. Con ambos, el agente `research`
  recibe `web_fetch(url, query)` en tiempo de ejecución (las plantillas y sus hashes no cambian).
- `web.py`: solo HTTPS, sin credenciales en la URL, hosts exactos o `*.dominio`, transporte propio que
  revisa cada redirección, tipos HTML/texto, 1 MB, 15 s, 3 redirecciones, extracción de texto sin
  scripts/estilos. Límite `MAD_RESEARCH_MAX_FETCHES` por tarea.
- Cada página pasa el Safety Guard; si no es segura no llega al agente. Los pasajes relevantes se añaden
  como evidencia `trust: "web"` con URL, título y `retrievedAt`, se citan y verifican como los documentos y
  se presentan como contenido de terceros no confiable. Lectura y veredicto quedan auditados.
- MADI muestra la procedencia de cada fuente abierta (página web con fecha de consulta y URL como texto,
  o recuerdo) — commit MADI `10db1f1`, Vitest **658 correctas**, `npm run check` sin errores.
- Validación MAD: `test_web_research.py` (extracción, allowlist, credenciales, redirección fuera de la lista,
  tipo, tamaño, 404; agente research con página citada, página insegura rechazada y dominio fuera de la
  lista). Suite MAD **355 correctas, 7 omitidas**; Ruff y formato correctos.

### C12 — ComfyUI opcional (P6-02)

- `media.py` separa `ObservedMedia` (observaciones de salud compartidas) de `NvidiaMedia`; `media_comfy.py`
  añade `ComfyMedia`. Con `MAD_COMFYUI_ENABLED`, `MAD_COMFYUI_URL` (en el sello) y `MAD_COMFYUI_WORKFLOW`
  las imágenes van a ese servidor; sin workflow, MAD no arranca con la opción activa.
- El workflow en formato API se valida al cargar (objeto de nodos con `"{{prompt}}"`) y se rellena sobre
  la estructura analizada: un prompt hostil no puede añadir nodos. `POST /prompt` → `/history/<id>` →
  `/view`; error del workflow, timeout y cancelación (que borra el trabajo de la cola) se informan.
- La imagen se acepta solo si sus bytes son PNG/JPEG/WebP, cabe en `MAD_MAX_MEDIA_BYTES` y Pillow la valida;
  el artefacto se guarda con la extensión correcta y registra prompt, semilla y `MAD_COMFYUI_MODEL`.
  Con ComfyUI no se ofrece video (`/v1/info.media.video` es `false`).
- Validación: `test_comfy.py` (relleno sin inyección, workflows inválidos, flujo completo, imágenes falsas o
  dañadas, error del workflow, cancelación, límite de tamaño, servicios y sello). Suite MAD **363 correctas, 7 omitidas, sin advertencias**.

### Validación manual informada por el usuario — 2026-10-22

El usuario indicó que completó con Docker el bloque de validación: demo P1 de punta a punta con modelos
reales, pruebas manuales en MADI (despliegues, parada de emergencia, aprobaciones, fuentes web),
migraciones en PostgreSQL y una release de laboratorio contra Docker. Esta sesión no tiene los registros
de esas pruebas: los estados de la tabla no se cambiaron a DONE por ello. Para cerrarlos, adjuntar
evidencia (logs, IDs de objetivo/release, capturas) en esta sección.

### C13 — Memoria por proyecto y ranking (P5-04, P5-06)

- Cada recuerdo guarda `project` (`repo:<nombre>`, `local:<id>` de MADI o `null`) y `expiresAt`
  (`MAD_MEMORY_TTL_DAYS`, 0 = nunca). `/v1/memory` los expone.
- `memory_search` toma 3× candidatos y ordena por relevancia × recencia × proyecto: mismo proyecto ×1.5,
  otro proyecto ×0.5, sin proyecto ×1; la recencia se reduce a la mitad cada `MAD_MEMORY_HALF_LIFE_DAYS`
  (180 por defecto) sin bajar de ¼. Los caducados y revocados no se recuerdan. Sin cambios de esquema.
- Validación: pruebas de pesos y caducidad, y de recuerdo con el mismo recuerdo puntuado 3× más en su
  proyecto que en otro. Suite MAD **365 correctas, 7 omitidas**; Ruff y formato correctos.

### C17 — Línea de tiempo de agentes en MADI (P4-07)

- Vista "Línea de tiempo" junto al grafo: tareas en un eje común (en curso hasta ahora, fin desconocido
  cuando MAD no lo envía), estado como texto y color, intentos, "Espera a: …" para dependencias sin
  terminar, tokens y costo por tarea y total (o "Uso no informado", nunca 0), espera de aprobaciones
  pendientes, errores y cancelar/reintentar con las guardas existentes. Accesible por teclado.
- Datos que MAD aún no envía (pendiente en el backend): `createdAt`/`decidedAt` de aprobaciones ya
  decididas en la evidencia, tiempos por intento, uso por tarea en el objetivo/SSE y plantilla en la tarea.
- Validación MADI: `npm run check` 0 errores; Vitest **665 correctas**. Commit MADI `7031ce6`.

### C14 — Conflictos entre fuentes (P5-02)

- El verificador lista, además de las afirmaciones, `conflicts`: puntos en que dos o más extractos dicen cosas
  distintas, con el tema, los ids (al menos dos válidos y distintos) y una nota; se descartan ids desconocidos y
  se limitan a 10. `verification.conflicts` es aditivo (`[]` en objetivos anteriores).
- Con conflictos, la primera ronda de corrección pide a la síntesis decir explícitamente que las fuentes no
  coinciden y citar cada lado; las rondas siguientes solo corrigen afirmaciones (no se gastan rondas porque el
  verificador siga viendo el desacuerdo). Recuentos en log y auditoría (`conflicts=N`).
- Validación: `test_conflicts.py` (parseo, límites, compatibilidad, y objetivo con dos documentos en desacuerdo
  que recibe exactamente una reescritura). Suite MAD **368 correctas, 7 omitidas**; Ruff y formato correctos.

### C15 — Pruebas inestables (P2-05)

- Una comprobación requerida (regresión o verificación del workflow) que falla se repite sobre el mismo árbol
  `MAD_CODE_FLAKY_RERUNS` veces (1 por defecto). Si una repetición pasa, la entrada queda `flaky: true`, se
  audita (`failed, then passed on rerun N`) y se cuenta en métricas. Con `MAD_CODE_FLAKY_POLICY=fail` (por
  defecto) la tarea sigue bloqueada con el motivo; con `pass` continúa marcada. Los errores del runner y las
  pruebas del ciclo de corrección no se repiten.
- Validación: `test_flaky.py` con un comando real que falla la primera vez y pasa después (política `fail` sin
  aprobación de apply, `pass` con apply, y sin repeticiones). Suite MAD **371 correctas, 7 omitidas**.

### C17 (seguimiento) — Datos de la línea de tiempo

- MAD ya enviaba por tarea `usage`, `costUsd`, `templateId/Version`, `startedAt/endedAt`, y en la evidencia las
  aprobaciones con `createdAt/decidedAt`; los parsers de MADI los descartaban. Ahora la línea de tiempo usa el
  uso de cada tarea en vivo por SSE (la evidencia queda como respaldo), muestra la plantilla y la espera real de
  las aprobaciones decididas. Vitest **669 correctas**; commit MADI `5b066c3`.

- C14 en MADI: la verificación lista "Las fuentes no coinciden en:" con el tema, los ids (cada uno abre su extracto) y la nota. Vitest **670 correctas**, `npm run check` sin errores.

### C18 — Artefacto inmutable en las releases (P3-06)

- `buildCommand` (un comando que declara su informe `artifact`) corre una vez tras las comprobaciones, en el
  runner de despliegue, y escribe `{"reference": "<registro>/<nombre>@sha256:<64 hex>", "sbom": …}`. MAD exige
  el digest (una etiqueta es mutable) y, si falta, la release falla antes de tocar cualquier entorno.
- La referencia queda en `release.artifact` y en cada paso `deploy`, y todos los comandos de la release reciben
  `MAD_RELEASE_ID`, `MAD_RELEASE_COMMIT`, `MAD_RELEASE_ENVIRONMENT` y `MAD_RELEASE_ARTIFACT` (nombres
  reservados; el runner solo acepta esas variables desde MAD). Funciona con cualquier registro: lo elige el
  comando del operador. No firma ni verifica la imagen en el registro.
- Validación: laboratorio con `build.py` que publica una referencia por digest y deploys que registran lo que
  reciben (los tres entornos, el mismo digest), build con solo etiqueta que no despliega nada, validación de
  configuración y del runner. Suite MAD **374 correctas, 7 omitidas**.

### C19 — OCR opcional (P5-08)

- `MAD_OCR_ENABLED=false` por defecto. Activo, una página de PDF sin capa de texto se renderiza (pdfplumber/
  pypdfium2, ya en dependencias) y la lee el programa OCR (`MAD_OCR_COMMAND`, Tesseract) por stdin, sin shell,
  con idiomas validados, 60 s por página y `MAD_OCR_MAX_PAGES`. El texto marca cada página "OCR: texto
  reconocido de una imagen". Una foto de documento subida a la base de conocimiento se convierte en texto en
  vez de rechazarse. Si se activa sin el programa instalado, la subida falla con un error claro.
- La imagen Docker instala Tesseract (español e inglés) solo con el build-arg `MAD_OCR=1` (también desde `.env`).
- Validación: `test_ocr.py` con un programa OCR simulado (PDF escaneado de una y varias páginas, límite de
  páginas, programa ausente, idiomas inválidos, imagen no válida y foto subida por HTTP que luego se encuentra
  en la búsqueda). Suite MAD **377 correctas, 7 omitidas**. No se construyó la imagen Docker ni se probó
  Tesseract real en este equipo.

### C20 — Galería en MADI (P6-04)

- Vista "Galería" en el panel MAD: imágenes y videos de los objetivos recientes (`GET /v1/media`), más nuevos
  primero, filtro por objetivo y tipo, 24 por página, vista ampliada con prompt/modelo/semilla/tamaño/fecha,
  teclado (←/→/Esc), abrir el objetivo y guardar. Los bytes llegan solo por la descarga autenticada de MAD a
  través de Rust (`mad_media_content`), con el tipo real comprobado (PNG/JPEG/WebP) y límite de tamaño;
  exportar escribe exactamente esos bytes con su extensión real (diálogo nativo en Windows, `~/Downloads`
  sin sobrescribir en macOS/Linux). Los videos se pueden guardar pero no reproducir: la CSP solo permite
  imágenes `data:` y no se amplió.
- Validación MADI: `npm run check` 0 errores; Vitest **678 correctas**; `cargo test` 272 + 6 + 13 + 32; clippy
  sin avisos. Commit MADI `1355d9b`. Huecos del backend: `/v1/media` sin paginar y sin miniaturas (C22).

### C21 — Hojas de cálculo, presentaciones y CSV (P5-08)

- `documents.py` detecta por contenido XLSX y PPTX además de DOCX. XLSX: una tabla Markdown por hoja con los
  valores guardados (cadenas compartidas, celdas en línea y el último resultado de las fórmulas), hasta 20 hojas,
  2000 filas y 50 columnas, avisando cuando corta. PPTX: texto por diapositiva en orden numérico y sus notas.
  CSV declarado como `text/csv` se acepta como texto. Solo biblioteca estándar, partes limitadas a 50 MB.
- Validación: `test_office_formats.py` con libros y presentaciones construidos a mano (hojas, celdas en línea,
  `|` escapado, hoja vacía, orden 1-2-10 de diapositivas, notas, CSV y archivos dañados). Suite MAD **380
  correctas, 7 omitidas**; Ruff y formato correctos.

### C22 — Paginación y miniaturas de la galería

- `GET /v1/media?offset=&limit=` (1–200) devuelve una página con `X-Total-Count`; sin parámetros, la lista completa
  como antes. `GET /v1/goals/{id}/artifacts/{aid}/thumbnail?size=` genera con Pillow una miniatura JPEG
  (32–512 px) solo para imágenes del propietario; rechaza videos (409) e imágenes dañadas o de más de 50 MP (422).
- Validación: `test_media_gallery.py` (página y total, propietario, miniatura real con proporción, video, imagen
  dañada, tamaño fuera de rango, límite de píxeles). Suite MAD **382 correctas, 7 omitidas**.
- MADI usa ambos: pide páginas de 24/100 con `X-Total-Count` (y pagina localmente con servidores anteriores),
  sigue pidiendo páginas si un filtro deja la pantalla corta, y carga la cuadrícula desde `/thumbnail` (JPEG de
  hasta 512 KB comprobado en Rust, con respaldo a la imagen completa si el servidor responde 404). La vista
  ampliada y el guardado son los únicos que descargan `/content`. Vitest **681 correctas**, `cargo test` 275 + 6 +
  13 + 32, clippy sin avisos; commit MADI `6a3c739`.

## MAD + MADI 3.0 — 2026-10-27

Prompt maestro 3.0 (servidor propio RTX 5090, modelos abiertos en Ollama, Dots, voz, notas, Jira y
comunicaciones). Fase 0 hecha solo como documentación, sin cambios de código:
`docs/mad-madi-3/auditoria.md` (inventario, matriz, dependencias, brechas), `adr.md` (ADR-001 a 010),
`arquitectura.md` (arquitectura, Model Router, estados, contratos, modelo de datos) y `plan.md`
(backlog y fases). Etiquetas de Ollama verificadas en ollama.com el 2026-10-27; licencias y VRAM
pendientes de confirmar.

| Ítem | Descripción | Estado |
|---|---|---|
| M3-00 | Auditoría, ADRs, contratos y plan | IMPLEMENTED (documentación) |
| M3-01 | Perfil `local-gpu`, scripts Linux, respaldo y métricas de GPU | IMPLEMENTED_UNVALIDATED: perfil `localgpu` (Ollama, `litellm/local.yaml`), `MAD_GUARD_FORMAT` llama-guard/qwen3guard fail-closed, `deploy/linux/mad.sh` con backup/restore; pytest 387 correctas + 7 omitidas, ruff limpio, compose resuelto, script probado en seco. Falta: servidor Ubuntu con la 5090, medición de VRAM, evaluación del guard y exportador de GPU |
| M3-02 | Model Registry y Router con colas y prioridades | PARTIAL (cerebro Bloque A: `docs/mad-madi-3/MAD_BRAIN_IMPLEMENTATION_STATUS.md`): colas por alias con prioridad, rechazo y capacidades (`model_gate.py`, flag apagado; activo en `localgpu`), `GET /v1/models`, métricas; `mad_api.bench` load/guard con corpus. Falta tabla editable, `model_usage` por organización/Dot, backoff y medición real |
| M3-03 | Pasos persistidos, efectos idempotentes, pausa/reanudación, scheduler | PENDING |
| M3-04 | Organizaciones y Dot Registry | PENDING |
| M3-05 | Skills de organización y memoria por Dot | PENDING (ADR-002: Qdrant) |
| M3-06 | Actividad de Dots y notificaciones | PENDING |
| M3-07 | Voz y notas | PENDING (ADR-008: `mad-voice` en servidor) |
| M3-08 | Integration Hub (Jira, Graph, Gmail, Slack) | PENDING (ADR-007: servidor, `cryptography`) |
| M3-09 | Document Engine, Planner y calendario | PENDING (ADR-009: dependencias autorizadas) |
| M3-10 | Widgets conectados (MADI) | PENDING |
| M3-11 | Seguridad, carga y caos | PENDING |
| M3-12 | Piloto | PENDING |
