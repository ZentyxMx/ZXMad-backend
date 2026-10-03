# Verificación de contratos externos (2026-10-03)

Verificado contra documentación oficial y endpoints en vivo el **2026-10-03**. Cuando se
apruebe el plan de MAD, esto pasa a `CLAUDE.md` como "Contratos verificados". Si algo de
aquí cambia, vuelve a verificarlo y actualiza la fecha. ⚠ = no se pudo confirmar.

## MCP

- **Versión vigente: `2026-07-28`** ("Modern"). Las anteriores (`2025-11-25`, `2025-06-18`,
  `2025-03-26`, `2024-11-05`) son "Legacy". Un cliente que habla las dos es "Dual-era".
  Fuente: https://modelcontextprotocol.io/specification/versioning
- **2026-07-28 es sin estado** (https://modelcontextprotocol.io/specification/2026-07-28/changelog):
  - Ya no hay `initialize`, `notifications/initialized` ni `Mcp-Session-Id`.
  - Cada request lleva en `_meta` las claves `io.modelcontextprotocol/protocolVersion`,
    `clientCapabilities` y `clientInfo`.
  - `server/discover` es obligatorio.
  - `subscriptions/listen` reemplaza al GET stream y a `resources/subscribe`.
  - MRTR (`resultType: "input_required"` + `inputRequests` + `requestState`) reemplaza a
    las requests servidor→cliente.
  - Cada resultado lleva `resultType`.
  - Ya no hay reanudación SSE (`Last-Event-ID`).
  - Las tasks pasan a ser una extensión.
- **Se quitó** `ping` y `logging/setLevel`.
- **Deprecado** (eliminación ≥ 2027-07-28): roots, sampling, logging, DCR (lo reemplaza
  CIMD) y el transporte HTTP+SSE de 2024-11-05.
- **stdio**: JSON-RPC UTF-8, un mensaje por línea, sin saltos de línea dentro del mensaje.
  stdout lleva solo MCP; stderr es libre y no indica error. Cierre: cerrar stdin, esperar y
  matar.
  - Compatibilidad: primero `server/discover`. Ante cualquier otro error o un timeout,
    caer a `initialize`, sin depender de un código de error concreto.
- **Streamable HTTP (2026)**: solo POST. `Accept: application/json, text/event-stream`.
  - Cabeceras obligatorias: `MCP-Protocol-Version`, `Mcp-Method`, y `Mcp-Name` en
    `tools/call`, `resources/read` y `prompts/get`.
  - Cerrar el stream es cancelar.
  - El servidor DEBE validar `Origin` (403) y, si es local, escuchar en 127.0.0.1.
  - 2025-11-25 todavía usa sesión, GET y `Last-Event-ID`.
  - Fuente: https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/streamable-http
- **ToolAnnotations: valores por defecto si faltan.** `readOnlyHint=false`,
  `destructiveHint=true`, `idempotentHint=false`, `openWorldHint=true`. Las anotaciones de un
  servidor no confiable son no confiables. Errores de negocio → `isError: true`.
  Fuente: https://modelcontextprotocol.io/specification/2026-07-28/server/tools
- **Elicitation**: el modo formulario NO sirve para secretos. El modo URL exige
  consentimiento y mostrar la URL completa.
- **OAuth (solo HTTP)**: 401 + `WWW-Authenticate: Bearer resource_metadata=…`.
  - Descubrimiento: Protected Resource Metadata (RFC 9728), luego RFC 8414 / OIDC.
  - Registro, en orden de preferencia: preregistrado, CIMD, DCR (deprecado; lleva
    `application_type: "native"`).
  - PKCE S256 es obligatorio; si el servidor no lo anuncia, no se sigue.
  - `resource=` (RFC 8707), validación de `iss` (RFC 9207) y redirect a localhost o HTTPS.
  - Fuente: https://modelcontextprotocol.io/specification/2026-07-28/basic/authorization
- **SDK `rmcp` 3.5.0** (2026-09-28, Tier 1, Apache-2.0, MSRV 1.88).
  - Habla 2026-07-28 y es compatible con ≤ 2025-11-25: cliente dual-era, MRTR, validación
    de Origin/cabeceras y OAuth completo.
  - **No incluye HTTP+SSE legado** (lo excluyen a propósito).
  - Requiere **reqwest 0.13**. Saca tres versiones mayores en 5 meses, así que conviene
    envolverlo en un trait propio y fijar la versión menor.
  - Fuentes: https://crates.io/crates/rmcp · https://github.com/modelcontextprotocol/rust-sdk

## A2A

- **Versión vigente: v1.0.1** (2026-05-28; la v1.0.0 es del 2026-03-12). Proyecto de la
  Linux Foundation, paquete proto `lf.a2a.v1`. En el cable solo se usa `"1.0"`.
  Fuentes: https://github.com/a2aproject/A2A/blob/v1.0.1/docs/specification.md ·
  https://github.com/a2aproject/A2A/blob/v1.0.1/specification/a2a.proto
- **Agent Card**: `/.well-known/agent-card.json`. La ruta `agent.json` era la de ≤ 0.2.6.
  - Campos obligatorios en v1.0: `name`, `description`, `supportedInterfaces[{url,
    protocolBinding, protocolVersion}]`, `version`, `capabilities`, `defaultInputModes`,
    `defaultOutputModes` y `skills[{id, name, description, tags}]`.
  - `securitySchemes` sigue el estilo OpenAPI.
  - La v0.3 usaba `url`/`preferredTransport`.
- **Métodos JSON-RPC v1.0 (PascalCase)**: `SendMessage`, `SendStreamingMessage`, `GetTask`,
  `ListTasks`, `CancelTask`, `SubscribeToTask`, `*TaskPushNotificationConfig` y
  `GetExtendedAgentCard`.
  - La v0.3 usa `message/send`, `message/stream`, `tasks/get`, `tasks/cancel` y
    `tasks/resubscribe`.
  - Cabecera `A2A-Version: 1.0`; si falta, se asume 0.3.
- **Estados v1.0**: `TASK_STATE_SUBMITTED|WORKING|COMPLETED|FAILED|CANCELED|INPUT_REQUIRED|
  REJECTED|AUTH_REQUIRED`. En la v0.3 son kebab en minúsculas.
- **Part (v1.0)**: un oneof `text|raw|url|data`, sin `kind`.
- **Streaming**: SSE; cada `data:` es una respuesta JSON-RPC con un `StreamResponse`.
- **SDK oficial Rust `a2a-lf`**: `a2a-lf` 0.4.1, `a2a-client-lf` 0.2.7 y `a2a-server-lf`
  0.5.1 (este último con axum 0.8). Están antes de 1.0 y **solo hablan v1.0**.
  Fuente: https://github.com/a2aproject/a2a-rs
- ⚠ Hay una inconsistencia en la spec: REST `SubscribeToTask` es POST según el texto y GET
  según el proto.

## Claude Code CLI (2.1.287 local, `claude.exe` nativo)

- **Flags verificados con `claude --help`**:
  - `-p`, `--output-format text|json|stream-json`, `--input-format stream-json` y
    `--include-partial-messages`.
  - `--permission-mode acceptEdits|auto|bypassPermissions|manual|dontAsk|plan` (`default`
    es alias de `manual`) y `--permission-prompts host|none`.
  - `--allowedTools`, `--disallowedTools`, `--tools`, `--mcp-config` y
    `--strict-mcp-config`.
  - `--resume`, `--session-id`, `--no-session-persistence`, `--add-dir`, `--model` y
    `--max-budget-usd`.
  - `--bare` (sin hooks ni CLAUDE.md; auth solo con `ANTHROPIC_API_KEY`).
- **Documentados pero ausentes de `--help`**: `--max-turns` y `--permission-prompt-tool`.
  Si no se pasa `--permission-mode`, el modo puede ser `auto`, así que siempre se pasa.
  `stream-json` va siempre con `--verbose`.
- **Eventos stream-json (NDJSON)**:
  - `system/init` (`session_id`, `tools`, `mcp_servers`, `permissionMode`).
  - `assistant` (`message.content[]`: text/thinking/tool_use; `parent_tool_use_id`).
  - `user` (tool_result).
  - `stream_event` (parciales).
  - `result` (`subtype` success|error_max_turns|error_during_execution|
    error_max_budget_usd, `total_cost_usd`, `usage`, `permission_denials`).
- **Los hooks sí se disparan en `-p`**. En `-p`, un `PermissionRequest` que nadie decide se
  deniega.
- **Agent SDK**: solo TS y Python; no hay SDK oficial de Rust. La documentación recomienda
  lanzar la CLI con `-p` desde otros lenguajes.
- **Política de Anthropic**: un producto de terceros no puede ofrecer el login ni los
  límites de claude.ai. MAD usa API key; el modo A usa el `claude` del propio usuario.
- Fuentes: https://code.claude.com/docs/en/cli-reference · https://code.claude.com/docs/en/headless ·
  https://code.claude.com/docs/en/hooks · https://code.claude.com/docs/en/agent-sdk/overview

## Codex CLI y Gemini CLI (no instalados aquí; datos de su documentación)

- **Codex**:
  - `codex exec --json` (eventos JSONL `thread.started`, `turn.*`, `item.*`),
    `-s read-only|workspace-write|danger-full-access` y `-a on-request|never`.
  - MCP en `~/.codex/config.toml`, sección `[mcp_servers.<id>]`. stdio usa `command`,
    `args`, `env`, `env_vars` y `cwd`; HTTP usa `url`, `bearer_token_env_var`,
    `http_headers` y `env_http_headers`.
  - Fuente: https://learn.chatgpt.com/docs/config-file/config-reference
- **Gemini CLI**:
  - `gemini -p`, `-o text|json|stream-json` y `--approval-mode default|auto_edit|yolo|plan`.
  - MCP en `~/.gemini/settings.json` → `mcpServers.<name>`, con exactamente uno de
    `command` (stdio), `url` (SSE) o `httpUrl` (streamable HTTP), además de `args`, `env`,
    `cwd`, `headers`, `timeout`, `trust`, `includeTools` y `excludeTools`.
  - Fuente: https://github.com/google-gemini/gemini-cli/tree/main/docs

## Imagen, video y texto por proveedor

- **Anthropic**: no tiene generación de imagen ni de video (entrada texto e imagen, salida
  texto). Fuente: https://platform.claude.com/docs/en/build-with-claude/vision
- **OpenAI, imagen**: `POST /v1/images/generations|edits` es síncrono (hasta unos 2 min) y
  devuelve `b64_json`.
  - Modelos vigentes: `gpt-image-2.5-sunburst`, `gpt-image-2.5-flare` y `gpt-image-2`.
  - `gpt-image-1` se apaga el 2026-10-23; `gpt-image-1-mini`/`1.5` el 2026-12-01; DALL·E ya
    no existe.
  - Fuentes: https://developers.openai.com/api/docs/guides/image-generation ·
    https://developers.openai.com/api/docs/deprecations
- **OpenAI, video**: **no existe**. Sora 2 y la API de Videos se apagaron el 2026-09-24.
  Fuente: https://developers.openai.com/api/docs/guides/video-generation
- **Gemini, imagen**: `gemini-3.1-flash-image`, `gemini-3.1-flash-lite-image` y
  `gemini-3-pro-image`. Son síncronos vía `/v1beta/interactions` (recomendado) o
  `generateContent` (legado).
  - Imagen 4 ya no existe y `gemini-2.5-flash-image` se apagó el 2026-10-02.
  - No hay capa gratuita para imagen ni video.
  - Fuentes: https://ai.google.dev/gemini-api/docs/image-generation ·
    https://ai.google.dev/gemini-api/docs/deprecations · https://ai.google.dev/gemini-api/docs/pricing
- **Gemini, video**: `gemini-omni-1.1-flash` (GA desde el 2026-08-27) vía `/v1beta/interactions`.
  Es síncrono con MP4 base64 de hasta unos 4 MB, o con `delivery: "uri"` y polling de
  `files/{id}`. Cuesta alrededor de **$0.10/s a 720p** y dura de 3 a 10 s (extensible a 40).
  - Veo 3.1 está deprecado y se apaga el **2026-10-22**: no se incluye.
  - Fuente: https://ai.google.dev/gemini-api/docs/omni
- **NVIDIA, texto**: `POST https://integrate.api.nvidia.com/v1/chat/completions`, compatible
  con OpenAI, con `Authorization: Bearer nvapi-…`.
  - **Nemotron 3 tiene `stream: true` por defecto**, así que se envía explícito.
  - Algunos modelos responden 202 + `NVCF-REQID` y se consulta
    `https://api.nvcf.nvidia.com/v2/nvcf/pexec/status/{id}` (⚠ falta confirmarlo con key).
  - Prueba gratuita sin tarjeta. ⚠ El rate limit no está publicado (unos 40 RPM según la
    comunidad).
  - `GET /v1/models/{id}` sin auth devuelve 200 o **410 Gone con la fecha de EOL**: sirve
    para validar la lista cerrada al arrancar.
  - Modelos vivos verificados: `nvidia/nemotron-3-ultra-550b-a55b`,
    `nvidia/nemotron-3-super-120b-a12b`, `nvidia/nemotron-3.5-lightning-30b-a3b`,
    `moonshotai/kimi-k3` (pide devolver `reasoning_content`), `z-ai/glm-5.3`,
    `z-ai/glm-5.3-flash`, `deepseek-ai/deepseek-v4.1-flash`, `poolside/laguna-xs-2.1`,
    `meta/muse-glimmer-30b`, `google/gemma-4-31b-it` y `openai/gpt-oss-20b`.
  - Ya muertos (410): `meta/llama-3.3-70b-instruct`, `deepseek-v4-*`, `openai/gpt-oss-120b`,
    `nemotron-3-nano-30b-a3b` y `qwen*`, entre otros.
  - Fuentes: https://integrate.api.nvidia.com/v1/models · https://build.nvidia.com/llms.txt
- **NVIDIA, imagen**: `POST https://ai.api.nvidia.com/v1/genai/black-forest-labs/{model}` →
  `artifacts[].base64` (JPEG).
  - Modelos: `flux.1-dev` (**licencia no comercial**), `flux.1-schnell`,
    `flux.1-kontext-dev` (edición, no comercial) y `flux.2-klein-4b`.
  - ⚠ Están marcados como "Download Available"; hay que confirmar con key que el endpoint
    alojado responde.
  - Fuente: https://docs.api.nvidia.com/nim/reference/black-forest-labs-flux_1-dev-infer
- **NVIDIA, video**: `nvidia/cosmos3-nano` ("Free Endpoint") en
  `POST https://ai.api.nvidia.com/v1/cosmos/nvidia/cosmos3-nano` (`text2video|image2video|…`,
  devuelve `b64_video`). ⚠ Sin auth la ruta dio 404: falta confirmarla con key.
  Fuente: https://build.nvidia.com/nvidia/cosmos3-nano

## Árbol de procesos

- **Windows: Job Object** (crear el job → lanzar con `CREATE_SUSPENDED | CREATE_NO_WINDOW` →
  `AssignProcessToJobObject` → reanudar los hilos con Toolhelp).
  - Con `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`, el árbol muere al cerrar el handle, incluso si
    MADI se cae.
  - Probado en este equipo: hijo y nieto murieron con `TerminateJobObject`, con
    `CloseHandle` y al matar al proceso dueño.
  - Features de `windows-sys` 0.61: `Win32_Foundation`, `Win32_Security`,
    `Win32_System_JobObjects`, `Win32_System_Threading` y
    `Win32_System_Diagnostics_ToolHelp`.
  - Fuente: https://learn.microsoft.com/en-us/windows/win32/procthread/job-objects
- **macOS/Linux**: `process_group(0)` (estable desde Rust 1.64) + `kill(-pgid, SIGTERM)` y
  luego `SIGKILL`. Un grupo NO muere si la app se cae.
- **`npm.cmd` en Windows**: `Command::new("npm")` no encuentra `.cmd`. Tras CVE-2024-24576,
  std escapa los argumentos de `.cmd` y rechaza `\r`/`\n`. Lo más seguro es evitar `cmd.exe`
  y lanzar `node.exe …\node_modules\npm\bin\npm-cli.js`.
  Fuente: https://blog.rust-lang.org/2024/04/09/cve-2024-24576/

## Entorno de este equipo (2026-10-03)

Windows 11 Pro 26200 · Node 24.21.0 · git 2.55.0 · rustc/cargo 1.99.0 (MSVC) · VS Build
Tools 2026 (C++) · WebView2 154 · Claude Code 2.1.287 · sin `gh`, `codex` ni `gemini`.
