# MAD + MADI 3.0 — Decisiones de arquitectura (ADR)

Estado: **Propuesta** salvo que se indique otra cosa. Las marcadas **Requiere decisión** cambian
algo que el prompt de 3.0 pide de otra forma o agregan dependencias; no se implementan hasta que
el usuario elija.

---

## ADR-001 Monolito modular + workers (Aceptada en principio)

**Contexto.** MAD ya es `mad-api` + `mad-worker` con leases en PostgreSQL y un `mad-runner`
aislado. El prompt pide evitar microservicios innecesarios.

**Decisión.** Los módulos nuevos (Dots, Scheduler, Notes, Documents, Integrations, Notifications,
Model Registry) son paquetes dentro de `mad_api/`, con rutas `/v1` propias. Solo se separan en
servicio aparte: lo que usa GPU (Ollama, voz si va en servidor) y lo que necesita otro perfil de
red (runner sin red, conectores con egress controlado).

**Consecuencias.** Un despliegue sigue siendo un `docker compose up`; los workers escalan con
`-Workers N` como hoy.

---

## ADR-002 Vectores: Qdrant o pgvector (**Aceptada 2026-10-27: conservar Qdrant**)

**Contexto.** El prompt pide PostgreSQL + pgvector para memoria. MAD usa Qdrant para la base de
conocimiento (`mad_chunks`, híbrido BM25 + denso con RRF, `tenant_id` con `is_tenant`) y para la
memoria (`mad_memory`), con aislamiento y revocación probados.

**Opciones.**
- **A (recomendada): conservar Qdrant.** Cero migración de datos; el aislamiento por tenant ya
  está; solo se añade la organización al prefijo del tenant. PostgreSQL sigue siendo la fuente
  durable (los recuerdos ya tienen su fila en `memories` con procedencia).
- **B: migrar a pgvector.** Un servicio menos; pero hay que reimplementar la búsqueda híbrida
  (BM25 + denso + RRF), reindexar y volver a probar aislamiento y revocación.

**Recomendación.** A. Reabrir solo si operar Qdrant resulta un problema real.

---

## ADR-003 Cola y eventos: NATS JetStream o Redis (**Aceptada 2026-10-27: NATS + PostgreSQL, sin Redis**)

**Contexto.** El prompt pide Redis como cola/caché. MAD usa NATS JetStream para eventos (replay
por id, sujeto por empleado, 7 días) y PostgreSQL para la cola durable de objetivos (leases).

**Opciones.**
- **A (recomendada): conservar NATS + leases en PostgreSQL.** Ya cubre lo que el prompt pide a
  Redis (cola durable, reparto entre workers, eventos en vivo). Las colas por prioridad del Model
  Router se implementan en el propio worker (semáforos por modelo y clase de prioridad).
- **B: añadir Redis** como caché y límite de tasa compartido. Hoy el límite compartido va a la
  tabla `rate_hits`; Redis lo abarataría con 50 usuarios, pero no es necesario para empezar.

**Recomendación.** A; añadir Redis solo si las pruebas de carga lo justifican.

---

## ADR-004 Inferencia local en la RTX 5090 (32 GB) (**Aceptada 2026-10-27: guard pequeño en Ollama, a evaluar**)

**Contexto.** Etiquetas verificadas en ollama.com el 2026-10-27:

| Uso | Etiqueta Ollama | Tamaño |
|---|---|---|
| Ligero | `qwen3.5:4b-q4_K_M` | 3,3 GB |
| General / agentes | `qwen3.5:9b-q4_K_M` | 6,6 GB |
| Código | `qwen3-coder:30b-a3b-q4_K_M` | 19 GB |
| Embeddings | `embeddinggemma:300m` | 622 MB, contexto 2K |

Las páginas de Ollama no indican licencia. Según sus fichas oficiales, Qwen3.5 y Qwen3-Coder se
publican con Apache 2.0 y EmbeddingGemma con los términos de Gemma (uso comercial permitido con
política de usos prohibidos). **Hay que confirmarlo en las fichas antes de la Fase 2**; no está
verificado en este documento.

Pesos sumados: 4b + 9b + embeddings ≈ 10,5 GB; con el coder ≈ 29,5 GB, sin contar la caché KV.
No caben los cuatro residentes con contextos útiles.

**Decisión propuesta.**
- Ollama detrás de LiteLLM (se conservan alias por rol: `mad-plan`, `mad-work`, `mad-code`,
  `mad-embed`), así MADI y el Brain no cambian.
- Residentes: 9b (plan/work) y embeddings. El 4b sustituye al 9b en tareas ligeras solo si las
  pruebas lo justifican. El coder se carga bajo demanda y descarga al 9b mientras corre; el Model
  Router serializa el coder (concurrencia 1) y lo prioriza por debajo de chat interactivo.
- `OLLAMA_MAX_LOADED_MODELS`, `OLLAMA_NUM_PARALLEL` y `keep_alive` por modelo se fijan tras
  medir (Fase 1); no se adivinan.

**Safety Guard (requiere decisión).** La regla 1 exige guard fail-closed. Hoy es Nemotron Safety
Guard 8B (≈16 GB en bf16 con vLLM), que no cabe junto al resto. Opciones:
- **A:** un guard pequeño servido por Ollama (candidatos a evaluar: Qwen3Guard, Llama Guard,
  ShieldGemma) medido contra el corpus de inyecciones.
- **B:** Nemotron Guard cuantizado en vLLM con `gpu_memory_utilization` bajo, compartiendo GPU.
- **C:** usar el 9b general con la plantilla del guard (menos fiable; no recomendado).

---

## ADR-005 Organización sobre departamento (Aceptada en principio)

**Decisión.** Nueva tabla `organizations`; `departments.organization_id` NOT NULL tras una
migración que crea una organización por defecto y asigna los departamentos existentes. Los
filtros actuales por empleado y departamento no cambian; se añade la comprobación de
organización en administración, integraciones y Dots compartidos. Tenants de Qdrant pasan a
`org:<id>:dept:<id>` con reindexado controlado o se conserva el prefijo actual y se añade
`org_id` como filtro adicional (preferida: sin reindexar).

**Pruebas obligatorias.** Acceso cruzado entre organizaciones en cada ruta nueva.

---

## ADR-006 Dots sobre el registro existente (Aceptada en principio)

**Decisión.** Un Dot es un manifiesto versionado (`dots`, `dot_versions`) que **compila** a lo que
ya existe: plantilla (`agent_factory`), skills fijadas por sha256, modelo por rol y autonomía. No
es un proceso permanente: se activa por instrucción, horario o evento, crea un objetivo normal y
termina. La personalidad es texto de presentación validado; la validación rechaza que el
manifiesto pida herramientas fuera de su plantilla o permisos que el Policy Engine no conceda.
Los ocho Dots iniciales (Astra, Orion, Nova, Kai, Luna, Blaze, Echo, Vera) son plantillas de
Dot por organización; varias necesitan conectores que aún no existen y se marcan
`available: false` hasta tenerlos (sin funcionalidades falsas).

---

## ADR-007 Integraciones del lado del servidor (**Aceptada 2026-10-27: opción A, `cryptography` autorizada**)

**Contexto.** Hoy Jira, Teams y otros viven en MADI (credenciales en el llavero del PC); MAD los
usa como llamadas `client`. Para Dots que trabajan con horario o sin MADI abierto, MAD necesita
sus propias credenciales.

**Opciones.**
- **A (recomendada):** Integration Hub en MAD con OAuth por usuario (Atlassian, Microsoft Graph,
  Google), tokens cifrados en `integration_credentials` con una clave del servidor
  (`MAD_SECRETS_KEY`, AES-GCM con la librería `cryptography`: dependencia nueva). Lectura,
  borrador y envío son capacidades separadas; envío siempre con aprobación.
- **B:** mantener todo en el cliente; los Dots solo trabajan con MADI abierto.

---

## ADR-008 Voz (**Aceptada 2026-10-27: servicio `mad-voice` en el servidor autorizado**)

**Opciones.**
- **A:** STT/TTS en el cliente MADI (ya transcribe reuniones con whisper local); MAD recibe texto.
  Sin audio en el servidor ni competencia por VRAM.
- **B:** servicio `mad-voice` en el servidor (faster-whisper + Piper, CPU por defecto); el audio
  viaja a MAD y no se conserva salvo política explícita.

**Recomendación.** A para dictado y comandos; B solo si se necesita voz desde clientes sin CPU
suficiente. La palabra clave siempre opcional y con consentimiento.

---

## ADR-009 Generación de documentos (**Aceptada 2026-10-27: python-docx, openpyxl, python-pptx y LibreOffice en contenedor**)

**Decisión propuesta.** Generación estructurada (JSON validado por el agente) separada del
renderizado: `python-docx` (DOCX), `openpyxl` (XLSX), `python-pptx` (PPTX), CSV/Markdown/TXT con
la librería estándar; PDF renderizando HTML con una librería de PDF o convirtiendo DOCX con
LibreOffice headless en un contenedor aparte (pesado: preguntar). Versiones en
`document_versions`, bytes en el volumen de artefactos.

---

## ADR-010 Despliegue en Ubuntu 24.04 (Aceptada en principio)

**Decisión.** Perfil `local-gpu` en compose (Ollama con GPU, sin vLLM ni NVIDIA nube), scripts
`deploy/linux/*.sh` (instalación, respaldo con `pg_dump` + snapshot de Qdrant, restauración,
rollback) además de `mad.ps1`. Caddy delante con TLS interno o certificado de la organización.
PostgreSQL, Qdrant, NATS y Ollama solo en la red `backend`, nunca publicados.

---

## Registro de decisiones del usuario (2026-10-27)

- ADR-002: conservar Qdrant. ADR-003: conservar NATS + PostgreSQL; Redis solo si las pruebas de
  carga lo justifican.
- ADR-004: guard pequeño en Ollama, elegido tras evaluarlo contra el corpus de inyecciones.
  Implementado: `MAD_GUARD_FORMAT` (`nemotron` por defecto, `llama-guard`, `qwen3guard`).
  Candidatos: `llama-guard3:8b-q4_K_M` y `llama-guard3:1b` (etiquetas oficiales de Ollama) y
  Qwen3Guard-Gen 0.6B/4B (Apache 2.0, detecta jailbreak en la entrada; sin etiqueta oficial en
  Ollama, solo GGUF de terceros: verificar procedencia antes de usarlo).
- Dependencias autorizadas: `cryptography`, `python-docx`, `openpyxl`, `python-pptx`, LibreOffice
  en contenedor aparte y el servicio de voz en el servidor. ADR-008 pasa a la opción B (sin
  descartar que MADI transcriba localmente cuando convenga).
