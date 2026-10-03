//! The tool loop: ask the model, run the tools it calls, send the results back, repeat until
//! it answers or a limit is reached. Used by the chat and by every MAD agent.

use std::collections::HashMap;

use serde::Serialize;
use tokio_util::sync::CancellationToken;

use super::seal::Seal;
use super::tools::{ToolBox, ToolOutcome};
use super::{
    ChainError, LlmChain, LlmRequest, Message, Part, ProviderId, Role, Route, StopReason,
    TextSink, Usage,
};

pub const DEFAULT_MAX_ROUNDS: u32 = 8;
/// The same call (tool + identical input) may run this many times; later repeats are refused.
const MAX_REPEATS: u32 = 2;

#[derive(Clone, Debug, Serialize)]
#[serde(tag = "type", rename_all = "camelCase")]
pub enum DialogEvent {
    Attempt { provider: ProviderId, model: String },
    ToolStart { id: String, name: String, detail: String },
    ToolEnd { id: String, name: String, ok: bool },
    /// One model call finished; used for live cost accounting.
    Turn { provider: ProviderId, model: String, usage: Usage },
}

#[derive(Debug, thiserror::Error)]
pub enum DialogError {
    #[error(transparent)]
    Chain(#[from] ChainError),
    #[error("cancelled")]
    Cancelled,
    #[error("{0}")]
    Stopped(String),
}

#[derive(Clone, Debug)]
pub struct DialogOutcome {
    pub text: String,
    pub messages: Vec<Message>,
    pub usage: Usage,
    pub provider: Option<ProviderId>,
    pub model: String,
    pub rounds: u32,
    pub tool_calls: u32,
    pub stop: StopReason,
}

/// Called before every model request with the usage so far. An `Err` stops the dialog
/// (budget exhausted, task cancelled by policy…).
pub type Guard<'a> = &'a (dyn Fn(&Usage) -> Result<(), String> + Send + Sync);

pub struct Dialog<'a> {
    pub chain: &'a LlmChain,
    pub route: Route,
    pub tools: Option<&'a dyn ToolBox>,
    pub max_rounds: u32,
    pub on_event: &'a (dyn Fn(DialogEvent) + Send + Sync),
    pub on_text: TextSink<'a>,
    pub guard: Option<Guard<'a>>,
    pub cancel: &'a CancellationToken,
}

impl Dialog<'_> {
    pub async fn run(&self, mut req: LlmRequest, seal: &mut Seal) -> Result<DialogOutcome, DialogError> {
        let wants_web = req.web_search;
        let mut usage = Usage::default();
        let mut route = self.route.clone();
        let mut provider = None;
        let mut rounds = 0u32;
        let mut tool_calls = 0u32;
        let mut seen: HashMap<String, u32> = HashMap::new();
        let mut final_round = false;

        loop {
            if self.cancel.is_cancelled() {
                return Err(DialogError::Cancelled);
            }
            if let Some(guard) = self.guard {
                guard(&usage).map_err(DialogError::Stopped)?;
            }
            rounds += 1;
            req.tools = match (self.tools, final_round) {
                (Some(t), false) => t.specs(seal),
                _ => Vec::new(),
            };
            req.web_search = wants_web && !final_round && seal.network_allowed();

            let on_attempt = |p: ProviderId, m: &str| {
                (self.on_event)(DialogEvent::Attempt { provider: p, model: m.to_string() });
            };
            let turn = self
                .chain
                .complete(&route, &req, &on_attempt, self.on_text, self.cancel)
                .await
                .map_err(|e| if e.cancelled() { DialogError::Cancelled } else { DialogError::Chain(e) })?;

            usage += turn.usage;
            (self.on_event)(DialogEvent::Turn {
                provider: turn.provider,
                model: turn.model.clone(),
                usage: turn.usage,
            });
            if provider != Some(turn.provider) {
                route = route.prefer(turn.provider);
            }
            provider = Some(turn.provider);
            let model = turn.model.clone();
            let calls = turn.tool_calls();
            let stop = turn.stop.clone();
            req.messages.push(Message { role: Role::Assistant, parts: turn.parts });

            if stop == StopReason::Pause && !final_round {
                continue;
            }
            let Some(tools) = self.tools.filter(|_| !calls.is_empty() && !final_round) else {
                let text = req.messages.last().map(Message::text).unwrap_or_default();
                return Ok(DialogOutcome {
                    text,
                    messages: req.messages,
                    usage,
                    provider,
                    model,
                    rounds,
                    tool_calls,
                    stop,
                });
            };

            let mut results = Vec::with_capacity(calls.len());
            for (id, name, input) in calls {
                if self.cancel.is_cancelled() {
                    return Err(DialogError::Cancelled);
                }
                tool_calls += 1;
                let signature = format!("{name}:{input}");
                let count = seen.entry(signature).or_insert(0);
                *count += 1;
                let detail = tools.describe(&name, &input);
                (self.on_event)(DialogEvent::ToolStart { id: id.clone(), name: name.clone(), detail });
                let outcome = if *count > MAX_REPEATS {
                    ToolOutcome::err("This exact call was already made. Use the earlier result or try something different.")
                } else if !tools.handles(&name) {
                    ToolOutcome::err(format!("Unknown tool: {name}"))
                } else {
                    tools.call(&name, &input, seal).await
                };
                (self.on_event)(DialogEvent::ToolEnd { id: id.clone(), name: name.clone(), ok: !outcome.is_error });
                results.push(Part::ToolResult {
                    call_id: id,
                    name,
                    content: outcome.content,
                    is_error: outcome.is_error,
                });
            }
            let mut msg = Message { role: Role::User, parts: results };
            if rounds >= self.max_rounds {
                final_round = true;
                msg.parts.push(Part::Text(
                    "The tool round limit was reached. Answer now with what you have; say what is missing.".into(),
                ));
            }
            req.messages.push(msg);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::testing::*;
    use crate::llm::tools::ReadTools;
    use crate::secrets::SecretKey;
    use crate::workspace::Sandbox;
    use serde_json::json;
    use std::sync::{Arc, Mutex};

    fn route() -> Route {
        Route(vec![(ProviderId::Nvidia, "m".into())])
    }

    fn project() -> (tempfile::TempDir, ReadTools) {
        let dir = tempfile::tempdir().unwrap();
        std::fs::write(dir.path().join("a.txt"), "contenido").unwrap();
        let tools = ReadTools::new(Arc::new(Sandbox::new([dir.path().to_path_buf()])));
        (dir, tools)
    }

    #[tokio::test]
    async fn runs_tools_then_answers() {
        let (_d, tools) = project();
        let provider = FakeProvider::new(
            ProviderId::Nvidia,
            Box::new(|req: &LlmRequest| {
                let last = req.messages.last().unwrap();
                if last.role == Role::User && last.parts.iter().any(|p| matches!(p, Part::ToolResult { .. })) {
                    Ok(text_turn("El archivo dice contenido"))
                } else {
                    Ok(tool_turn("c1", "read_file", json!({"path":"a.txt"})))
                }
            }),
        );
        let chain = LlmChain::with_providers(secrets_with(&[SecretKey::NvidiaApiKey]), vec![provider.clone()]);
        let events = Mutex::new(Vec::new());
        let on_event = |e: DialogEvent| events.lock().unwrap().push(e);
        let cancel = CancellationToken::new();
        let dialog = Dialog {
            chain: &chain,
            route: route(),
            tools: Some(&tools),
            max_rounds: 8,
            on_event: &on_event,
            on_text: &|_| {},
            guard: None,
            cancel: &cancel,
        };
        let mut seal = Seal::new();
        let out = dialog.run(LlmRequest::new("s", vec![Message::user("lee a.txt")]), &mut seal).await.unwrap();
        assert_eq!(out.text, "El archivo dice contenido");
        assert_eq!(out.rounds, 2);
        assert_eq!(out.tool_calls, 1);
        assert_eq!(out.usage.input_tokens, 20);
        let tool_result = out.messages.iter().find_map(|m| m.parts.iter().find_map(|p| match p {
            Part::ToolResult { content, .. } => Some(content.clone()),
            _ => None,
        }));
        assert!(tool_result.unwrap().contains("contenido"));
        assert!(events.lock().unwrap().iter().any(|e| matches!(e, DialogEvent::ToolEnd { ok: true, .. })));
    }

    #[tokio::test]
    async fn stops_tool_loops_at_the_round_limit() {
        let (_d, tools) = project();
        let provider = FakeProvider::new(
            ProviderId::Nvidia,
            Box::new(|req: &LlmRequest| {
                if req.tools.is_empty() {
                    Ok(text_turn("me rindo"))
                } else {
                    Ok(tool_turn("c", "read_file", json!({"path":"a.txt"})))
                }
            }),
        );
        let chain = LlmChain::with_providers(secrets_with(&[SecretKey::NvidiaApiKey]), vec![provider.clone()]);
        let cancel = CancellationToken::new();
        let dialog = Dialog {
            chain: &chain,
            route: route(),
            tools: Some(&tools),
            max_rounds: 4,
            on_event: &|_| {},
            on_text: &|_| {},
            guard: None,
            cancel: &cancel,
        };
        let out = dialog.run(LlmRequest::new("s", vec![Message::user("x")]), &mut Seal::new()).await.unwrap();
        assert_eq!(out.text, "me rindo");
        assert_eq!(provider.calls(), 5);
        // Repeats beyond the limit were refused, not executed.
        let refused = out.messages.iter().flat_map(|m| m.parts.iter()).filter(|p| matches!(p, Part::ToolResult { is_error: true, .. })).count();
        assert_eq!(refused, 2);
    }

    #[tokio::test]
    async fn guard_and_cancel_stop_the_dialog() {
        let provider = FakeProvider::new(ProviderId::Nvidia, Box::new(|_| Ok(text_turn("x"))));
        let chain = LlmChain::with_providers(secrets_with(&[SecretKey::NvidiaApiKey]), vec![provider]);
        let cancel = CancellationToken::new();
        let guard = |_: &Usage| Err("presupuesto agotado".to_string());
        let dialog = Dialog {
            chain: &chain,
            route: route(),
            tools: None,
            max_rounds: 8,
            on_event: &|_| {},
            on_text: &|_| {},
            guard: Some(&guard),
            cancel: &cancel,
        };
        let err = dialog.run(LlmRequest::new("s", vec![Message::user("x")]), &mut Seal::new()).await.unwrap_err();
        assert!(matches!(err, DialogError::Stopped(m) if m == "presupuesto agotado"));
        cancel.cancel();
        let dialog = Dialog { guard: None, ..dialog };
        let err = dialog.run(LlmRequest::new("s", vec![Message::user("x")]), &mut Seal::new()).await.unwrap_err();
        assert!(matches!(err, DialogError::Cancelled));
    }
}
