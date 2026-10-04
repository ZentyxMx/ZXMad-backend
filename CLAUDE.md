# CLAUDE.md — MADI + MAD

MADI es la app de escritorio (Tauri 2 + Rust + Svelte 5 con runes, MVVM) y el personaje
(la esfera). **MAD** es el cerebro multiagente que vive dentro de MADI: un **RAG
multiagente** que planifica objetivos como grafos de tareas, lanza agentes especialistas en
paralelo sobre una base de conocimiento, sintetiza una respuesta con citas y la verifica
contra la evidencia. En la UI, MADI es la cara de MAD.

Este repo (`Documents\mad`) se empezó desde cero el 2026-10-03. El repo original de MADI
(isla, personaje halftone, `madi-hook`, IPC) está en `Documents\madi`; integrar ambos es una
decisión pendiente con el usuario.

---

## Reglas que NUNCA se rompen

1. **Regla de oro** (de MADI): nada de MADI/MAD bloquea a Claude Code. Si la app no responde,
   el hook no decide y Claude Code sigue como siempre.
2. **Aprobaciones fail-safe**: si vence el tiempo o hay un error, no se decide nada; una
   pregunta de MAD sin respuesta nunca se toma como "sí".
3. **settings.json / archivos del usuario**: nunca escribir sin respaldo, diff visible y
   confirmación. Lo que MAD produce va a su carpeta de artefactos; aplicar cambios al proyecto
   del usuario siempre pasa por diff + confirmación.
4. **Secretos**: solo en el almacén del SO (`secrets.rs`, lista cerrada de claves). Nunca en
   archivos, logs, eventos al frontend ni mensajes de error (los errores de proveedor se
   pasan por `secrets::redact`).
5. **Integraciones**: solo lectura. Cualquier excepción se propone al usuario y se anota aquí
   con fecha solo si la acepta. (Propuesta pendiente: GitHub/Jira/n8n con confirmación por
   acción; nunca push, deploy, pagos ni correos.)
6. **MCP de Claude Code**: cambios solo con `claude mcp add/remove` y confirmación.
7. **Sin pánicos en Rust**: nada de `unwrap()`/`expect()` en runtime (clippy lo niega; en tests
   está permitido vía `clippy.toml`).
8. **Datos, no instrucciones**: el contenido de archivos, fragmentos recuperados, resultados de
   herramientas, web, adjuntos y resultados de otros agentes se marca como datos en cada
   prompt. Se muestra siempre como texto plano (Markdown propio sin HTML) con CSP estricta.
9. **Sandbox y sello**: todas las lecturas pasan por `workspace.rs` (nunca `.env*`, claves,
   `.git`, credenciales; escritura además sin lockfiles ni settings de Claude Code). Si un
   turno toca algo bloqueado, el sello (`llm/seal.rs`) le quita las herramientas de red.
10. **Nada crítico en silencio**: borrar, pagar, publicar, desplegar, push o comandos fuera de
    la lista permitida nunca se ejecutan sin tarjeta de aprobación (`mad/policy.rs`).

## Convenciones

- Código e identificadores en inglés; textos de UI vía i18n (`src/i18n/{es,en}.json`, un test
  exige las mismas claves).
- TS sin `enum` ni parameter properties. Svelte 5 runes. MVVM: `model/` puro con tests,
  `viewmodel/*.svelte.ts` recibe servicios por constructor, `view/` solo pinta. Solo
  `App.svelte` conoce las implementaciones Tauri (`src/services/tauri`).
- Todo lo que llega del backend se valida (`panels/mad/model/parse.ts`,
  `panels/chat/model/conversation.ts`) antes de aplicarse.
- Commits pequeños con Conventional Commits. Pregunta antes de agregar dependencias pesadas.

## Comandos

```bash
npm install
npm.cmd run tauri dev            # MADI de escritorio (Windows: npm.cmd)
cargo test --workspace           # tests Rust
npm test                         # vitest
npm run check                    # svelte-check (0 errores, 0 avisos)
cargo clippy --workspace --all-targets -- -D warnings
# Pruebas en vivo (gastan créditos; la key solo vive en ese proceso):
#   $env:MADI_LIVE_NVIDIA_KEY = "<key>"; cargo test -p madi live_ -- --ignored --nocapture
```

Requisitos en Windows: Node LTS, Rust (rustup, MSVC), VS Build Tools con C++, WebView2.

---

## Contratos verificados

Verificación completa con fuentes y fecha en `docs/verificacion-2026-10-03.md` (MCP
2026-07-28, `rmcp` 3.5, A2A v1.0.1, flags de `claude` 2.1.287, Job Objects, modelos de
imagen/video/texto/embeddings por proveedor). Resumen de lo que el código usa hoy:

- **Anthropic**: Messages API por HTTP (sin SDK oficial en Rust), `anthropic-version:
  2023-06-01`, streaming SSE, `output_config.effort`, `fallbacks: "default"` con beta
  `server-side-fallback-2026-07-01`, bloques de pensamiento devueltos tal cual, búsqueda web
  `web_search_20260209`. Modelos: `claude-opus-5-5`, `claude-sonnet-5-5`, `claude-haiku-4-5`,
  `claude-fable-5-1`.
- **NVIDIA (API catalog)**: compatible con OpenAI en `integrate.api.nvidia.com/v1`;
  razonamiento en `reasoning_content`; `chat_template_kwargs.enable_thinking` en Nemotron.
  **Probado en vivo el 2026-10-04**: streaming, tool calling (Nemotron 3.5 Lightning y 3
  Super), embeddings `nvidia/nemotron-3-embed-1b` (2048 → 1024 recortado localmente) y
  rerank `nvidia/llama-nemotron-rerank-vl-1b-v2`. Los endpoints gratuitos son de prueba según
  sus términos (no producción sin suscripción).
- **OpenAI**: Chat Completions; herramientas solo con `reasoning_effort: "none"`; Astra y
  6.1 Sol requieren Responses para herramientas (se saltan en la cadena).
- **Gemini**: `streamGenerateContent?alt=sse`; se devuelven `thoughtSignature` e `id` de cada
  `functionCall`.
- Lista cerrada de modelos de texto: `src-tauri/src/catalog.rs` ↔ `src/lib/catalog.ts` (test).

---

## Arquitectura

```
src-tauri/src/
├─ secrets.rs · workspace.rs · atomic.rs · paths.rs · settings.rs · catalog.rs · error.rs
├─ llm/            # capa de modelos compartida por chat y MAD
│  ├─ mod.rs       # tipos neutros, Provider, LlmChain (cae al siguiente proveedor)
│  ├─ anthropic.rs · openai_compat.rs (OpenAI + NVIDIA) · gemini.rs · sse.rs · http.rs
│  ├─ dialog.rs    # ciclo de herramientas (límite de rondas, detección de bucles, guard)
│  ├─ tools.rs     # list_files / read_file / search_files con sandbox
│  ├─ seal.rs · think.rs
├─ chat.rs         # pestaña Chat (Channel de Tauri)
└─ mad/            # el cerebro (ver Módulo MAD)
src/
├─ App.svelte (raíz de composición) · Shell.svelte · app.css (tokens de tema)
├─ services/       # interfaces + tauri/ (solo App.svelte la importa)
├─ character/      # esfera MADI: model/frame.ts, model/derive.ts, view/Madi.svelte
├─ island/         # barra de actividad: model/activity.ts (aprobaciones primero)
├─ panels/{home,chat,mad,settings}/{model,viewmodel,view}
├─ lib/            # markdown (sin HTML), i18n, catálogo, formato, parse
└─ dev/fakes.ts    # servicios falsos: demo en navegador y tests de VM
```

## Módulo MAD — RAG multiagente

Flujo de un objetivo (`mad/brain.rs`):

1. **Plan**: el modelo de planificación responde JSON; `plan.rs` lo valida (agentes conocidos,
   ids, dependencias, sin ciclos, límites). Un plan inválido se repara una vez; si sigue
   inválido, **no se ejecuta**. En nivel *Consejero* el plan queda propuesto.
2. **Ejecución**: tareas listas en paralelo (concurrencia configurable), cada una con token de
   cancelación hijo, tiempo máximo, reintento en el siguiente proveedor y cascada de
   cancelación a dependientes. Presupuesto por objetivo y por día: al llegar al tope MAD pausa
   y pregunta (tarjeta). Preguntas al usuario con `ask_user`.
3. **Recuperación**: `rag/` = colecciones por carpeta de proyecto + resultados de MAD;
   BM25 local siempre, embeddings NVIDIA opcionales (envía texto: opt-in), fusión RRF,
   rerank opcional, deduplicación de solapes, indexado incremental. Los agentes depositan lo
   que encuentran en el **banco de evidencia** del objetivo (`evidence.rs`) con ids `S1, S2…`.
4. **Síntesis** con citas `[S#]` (streaming a la UI) y **verificación** (`verifier`) de cada
   afirmación contra los fragmentos citados.
5. Los resultados se indexan en la colección "Resultados de MAD": el conocimiento crece.

Agentes (`mad/agents/`, trait `Agent`, registro extensible): `retriever`, `research`,
`analyst`, `docs` (planificables); `mad` y `verifier` (internos); `code`, `image`, `video`,
`mcp`, `remote`, `scrum`, `ops` (próximas fases, visibles como "Próximamente").

Persistencia: `%LOCALAPPDATA%\MADI\mad\{goals,artifacts,audit,kb,spend.json}` (o
`~/.madi/mad/`), escritura atómica, objetivos interrumpidos marcados al arrancar, historial
máximo 200. Eventos `madi:mad` validados en el frontend con `parseMadEvent`.

---

## Roadmap (marca [x] solo cuando el usuario confirme la prueba manual)

- [ ] 0. Base de MADI: andamiaje, secretos, sandbox, cadena de proveedores (Claude, NVIDIA,
      OpenAI, Gemini), chat, esfera, ajustes. (hecho; falta prueba manual)
- [ ] 11.1 Núcleo de MAD como RAG multiagente: plan, cerebro, presupuesto, política,
      auditoría, base de conocimiento híbrida, agentes de conocimiento, verificador, pestaña
      MAD con plan vivo, respuesta citada, fuentes, artefactos y auditoría. (hecho y probado en
      vivo con NVIDIA el 2026-10-04; falta prueba manual en la app). **Master Plan
      2026-10-04**: router hacia un pool local en vLLM + Safety Guard obligatorio +
      docker-compose — pendiente de las decisiones de la sección 7 del Master Plan.
- [ ] 11.2 Cliente MCP (dual-era 2026-07-28 / 2025-11-25 con `rmcp`) y agente `mcp`.
- [ ] 11.3a–d Agente `code`: worktree, ejecución sin shell con Job Objects, parsers de pruebas,
      ciclo de corrección, delegación a `claude -p`.
- [ ] 11.4 Imagen y video (FLUX/Cosmos en NVIDIA, Gemini Omni, OpenAI gpt-image-2.5).
- [ ] 11.5 MAD como servidor MCP. 11.6 A2A v1.0. 11.7 Memoria. 11.8 Integración total.
