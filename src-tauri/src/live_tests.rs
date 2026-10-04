//! Live smoke tests against real providers. Ignored by default; they spend real credits.
//!
//! ```text
//! $env:MADI_LIVE_NVIDIA_KEY = "<key>"; cargo test -p madi live_ -- --ignored --nocapture
//! ```
//! The key only lives in that process's environment: it is never stored or logged. These
//! tests also validate the OpenAI-compatible adapter that a local vLLM server uses.

use std::sync::{Arc, Mutex};
use std::time::Duration;

use serde_json::json;
use tokio_util::sync::CancellationToken;

use crate::llm::{Effort, LlmChain, LlmRequest, Message, ProviderId, Route, ToolSpec};
use crate::mad::rag::embed::{EmbedKind, Embedder, NVIDIA_RERANK_MODEL, NVIDIA_RERANK_URL, NvidiaEmbedder};
use crate::mad::rag::rerank::{NvidiaReranker, Reranker};
use crate::secrets::{SecretKey, Secrets};

fn key() -> Option<String> {
    std::env::var("MADI_LIVE_NVIDIA_KEY").ok().filter(|k| !k.trim().is_empty())
}

fn chain(key: &str) -> Arc<LlmChain> {
    let secrets = Secrets::memory();
    if secrets.set(SecretKey::NvidiaApiKey, key).is_err() {
        panic!("invalid key format");
    }
    match LlmChain::new(Arc::new(secrets)) {
        Ok(c) => Arc::new(c),
        Err(_) => panic!("http client"),
    }
}

const FAST: &str = "nvidia/nemotron-3.5-lightning-30b-a3b";

#[tokio::test]
#[ignore = "live: spends NVIDIA credits"]
async fn live_nvidia_chat_streams_text() {
    let Some(key) = key() else { return };
    let chain = chain(&key);
    let mut req = LlmRequest::new("Answer in Spanish, one short sentence.", vec![Message::user("Saluda a MADI.")]);
    req.max_tokens = 200;
    req.effort = Effort::Low;
    let streamed = Mutex::new(String::new());
    let turn = chain
        .complete(
            &Route(vec![(ProviderId::Nvidia, FAST.into())]),
            &req,
            &|_, _| {},
            &|t| streamed.lock().map(|mut s| s.push_str(t)).unwrap_or(()),
            &CancellationToken::new(),
        )
        .await
        .map_err(|e| e.to_string());
    let turn = turn.unwrap_or_else(|e| panic!("chat failed: {e}"));
    eprintln!("text: {:?} usage: {:?}", turn.text(), turn.usage);
    assert!(!turn.text().trim().is_empty());
    assert!(!streamed.lock().map(|s| s.clone()).unwrap_or_default().is_empty(), "nothing was streamed");
}

#[tokio::test]
#[ignore = "live: spends NVIDIA credits"]
async fn live_nvidia_tool_calling() {
    let Some(key) = key() else { return };
    let chain = chain(&key);
    let mut req = LlmRequest::new(
        "You can call tools. Use get_weather to answer weather questions.",
        vec![Message::user("¿Qué tiempo hace en Monterrey? Usa la herramienta.")],
    );
    req.tools = vec![ToolSpec {
        name: "get_weather".into(),
        description: "Current weather for a city.".into(),
        schema: json!({"type":"object","properties":{"city":{"type":"string"}},"required":["city"]}),
    }];
    req.max_tokens = 1000;
    for model in [FAST, "nvidia/nemotron-3-super-120b-a12b"] {
        let turn = chain
            .complete(&Route(vec![(ProviderId::Nvidia, model.into())]), &req, &|_, _| {}, &|_| {}, &CancellationToken::new())
            .await
            .unwrap_or_else(|e| panic!("{model}: {e}"));
        let calls = turn.tool_calls();
        eprintln!("{model}: stop={:?} calls={calls:?}", turn.stop);
        assert_eq!(calls.first().map(|c| c.1.as_str()), Some("get_weather"), "{model} did not call the tool");
    }
}

#[tokio::test]
#[ignore = "live: spends NVIDIA credits"]
async fn live_nvidia_embeddings_and_rerank() {
    let Some(key) = key() else { return };
    let http = reqwest::Client::new();
    let cancel = CancellationToken::new();
    let embedder = NvidiaEmbedder::default_model();
    let rows = embedder
        .embed(&http, &key, &["¿Cómo se aprueban los permisos?".to_string()], EmbedKind::Query, &cancel)
        .await
        .unwrap_or_else(|e| panic!("embeddings: {e}"));
    eprintln!("embedding dims: {}", rows[0].len());
    assert_eq!(rows[0].len(), 1024);
    let reranker = NvidiaReranker { model: NVIDIA_RERANK_MODEL.into(), url: NVIDIA_RERANK_URL.into() };
    let order = reranker
        .rerank(
            &http,
            &key,
            "aprobar permisos",
            &["La esfera cambia de color.".to_string(), "MADI aprueba permisos con Permitir o Denegar.".to_string()],
            &cancel,
        )
        .await
        .unwrap_or_else(|e| panic!("rerank: {e}"));
    eprintln!("rerank: {order:?}");
    assert_eq!(order.first().map(|o| o.0), Some(1));
}

#[tokio::test(flavor = "multi_thread")]
#[ignore = "live: spends NVIDIA credits"]
async fn live_mad_goal_end_to_end() {
    use crate::mad::brain::{Brain, SettingsSource, SubmitRequest};
    use crate::mad::events::{Emitter, MadEvent};
    use crate::mad::goal::GoalState;
    use crate::settings::Settings;

    let Some(key) = key() else { return };
    let data = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
    let project = tempfile::tempdir().unwrap_or_else(|e| panic!("{e}"));
    let write = |name: &str, text: &str| std::fs::write(project.path().join(name), text).unwrap_or_else(|e| panic!("{e}"));
    write(
        "aprobaciones.md",
        "# Aprobaciones\nMADI recibe el evento PermissionRequest de Claude Code y muestra una tarjeta con Denegar (N), Permitir (Y) o Siempre.\nSi nadie responde en 120 segundos el hook no decide y Claude Code pregunta en la terminal.\n",
    );
    write("personaje.md", "# Personaje\nMADI es una esfera de puntos que cambia de color según el ánimo: violeta trabajando, ámbar esperando permiso.\n");
    write("regla_de_oro.md", "# Regla de oro\nSi la app no corre, madi-hook termina con código 0 sin imprimir nada en menos de 150 ms.\n");

    let mut settings = Settings { project_roots: vec![project.path().to_string_lossy().into_owned()], ..Settings::default() };
    settings.mad.semantic_search = true;
    settings.mad.rerank = true;
    settings.mad.max_tasks = 4;
    let source: SettingsSource = Arc::new(move || settings.clone());
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<MadEvent>();
    let emit: Emitter = Arc::new(move |e| {
        let _ = tx.send(e);
    });
    let brain = Brain::new(data.path(), chain(&key), source, emit);
    brain.sync_knowledge(false).await;
    let kb = brain.knowledge();
    eprintln!("knowledge: {:?}", kb.iter().map(|c| (&c.name, c.files, c.chunks, c.semantic)).collect::<Vec<_>>());
    assert!(kb.iter().any(|c| c.semantic && c.files == 3), "semantic index not built");

    let id = brain
        .submit(SubmitRequest {
            text: "¿Cómo aprueba permisos MADI y qué pasa si nadie responde? Responde en 3 frases con fuentes.".into(),
            ..SubmitRequest::default()
        })
        .unwrap_or_else(|e| panic!("submit: {e}"));
    let deadline = tokio::time::Instant::now() + Duration::from_secs(600);
    loop {
        let event = tokio::time::timeout_at(deadline, rx.recv()).await.unwrap_or_else(|_| panic!("timeout")).unwrap_or_else(|| panic!("closed"));
        match &event {
            MadEvent::Plan { tasks, .. } => eprintln!("plan: {:?}", tasks.iter().map(|t| (&t.id, &t.agent, &t.title)).collect::<Vec<_>>()),
            MadEvent::Log { task_id, line, .. } => eprintln!("[{task_id}] {:?} {}", line.kind, line.text),
            MadEvent::Done { state, .. } => {
                eprintln!("done: {state:?}");
                break;
            }
            _ => {}
        }
    }
    let goal = brain.goal(&id).unwrap_or_else(|e| panic!("{e}"));
    eprintln!("answer:\n{}", goal.answer.clone().unwrap_or_default());
    eprintln!("evidence: {}", goal.evidence.len());
    eprintln!("verification: {:?}", goal.verification.as_ref().map(|v| (v.supported, v.unsupported, v.contradicted)));
    assert_eq!(goal.state, GoalState::Done, "error: {:?}", goal.error);
    assert!(!goal.evidence.is_empty(), "no evidence retrieved");
}
