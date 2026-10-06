//! Text model layer shared by the chat and by MAD.
//!
//! Provider-neutral messages go in, a streamed turn comes out. [`LlmChain`] tries the
//! providers of a [`Route`] in order: when one has no key, runs out of credits, rejects the
//! key, is rate limited or overloaded, the next one takes over.

pub mod anthropic;
pub mod dialog;
pub mod gemini;
pub(crate) mod http;
pub mod openai_compat;
pub mod seal;
pub mod sse;
pub mod think;
pub mod tools;

pub use http::http_json;

use std::collections::HashMap;
use std::sync::Arc;
use std::time::Duration;

use futures_util::future::BoxFuture;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio_util::sync::CancellationToken;

use crate::secrets::{SecretKey, Secrets};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "lowercase")]
pub enum ProviderId {
    Anthropic,
    Nvidia,
    Openai,
    Gemini,
}

impl ProviderId {
    pub const ALL: [ProviderId; 4] = [
        ProviderId::Anthropic,
        ProviderId::Nvidia,
        ProviderId::Openai,
        ProviderId::Gemini,
    ];

    pub fn as_str(self) -> &'static str {
        match self {
            ProviderId::Anthropic => "anthropic",
            ProviderId::Nvidia => "nvidia",
            ProviderId::Openai => "openai",
            ProviderId::Gemini => "gemini",
        }
    }

    /// Keys tried in order for text requests.
    pub fn secret_keys(self) -> &'static [SecretKey] {
        match self {
            ProviderId::Anthropic => &[SecretKey::AnthropicApiKey],
            ProviderId::Nvidia => &[SecretKey::NvidiaApiKey, SecretKey::NvidiaMediaApiKey],
            ProviderId::Openai => &[SecretKey::OpenaiApiKey],
            ProviderId::Gemini => &[SecretKey::GeminiApiKey],
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Role {
    User,
    Assistant,
}

#[derive(Clone, Debug, PartialEq)]
pub enum Part {
    Text(String),
    ToolCall { id: String, name: String, input: Value },
    ToolResult { call_id: String, name: String, content: String, is_error: bool },
    /// Provider-specific content (thinking blocks, server tool results, signatures) replayed
    /// verbatim to the same provider and ignored by the others.
    Opaque { provider: ProviderId, value: Value },
}

#[derive(Clone, Debug, PartialEq)]
pub struct Message {
    pub role: Role,
    pub parts: Vec<Part>,
}

impl Message {
    pub fn user(text: impl Into<String>) -> Self {
        Self { role: Role::User, parts: vec![Part::Text(text.into())] }
    }

    pub fn assistant(text: impl Into<String>) -> Self {
        Self { role: Role::Assistant, parts: vec![Part::Text(text.into())] }
    }

    pub fn text(&self) -> String {
        self.parts
            .iter()
            .filter_map(|p| match p {
                Part::Text(t) => Some(t.as_str()),
                _ => None,
            })
            .collect::<Vec<_>>()
            .join("")
    }

    pub fn opaque(&self, provider: ProviderId) -> Option<&Value> {
        self.parts.iter().find_map(|p| match p {
            Part::Opaque { provider: p2, value } if *p2 == provider => Some(value),
            _ => None,
        })
    }
}

#[derive(Clone, Debug, PartialEq)]
pub struct ToolSpec {
    pub name: String,
    pub description: String,
    pub schema: Value,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "lowercase")]
pub enum Effort {
    Low,
    #[default]
    Medium,
    High,
}

impl Effort {
    pub fn as_str(self) -> &'static str {
        match self {
            Effort::Low => "low",
            Effort::Medium => "medium",
            Effort::High => "high",
        }
    }
}

#[derive(Clone, Debug)]
pub struct LlmRequest {
    pub system: String,
    pub messages: Vec<Message>,
    pub tools: Vec<ToolSpec>,
    /// Server-side web search where the provider offers it (Anthropic today).
    pub web_search: bool,
    pub max_tokens: u32,
    pub effort: Effort,
    /// The answer must be a single JSON object.
    pub json: bool,
}

impl LlmRequest {
    pub fn new(system: impl Into<String>, messages: Vec<Message>) -> Self {
        Self {
            system: system.into(),
            messages,
            tools: Vec::new(),
            web_search: false,
            max_tokens: 16_000,
            effort: Effort::Medium,
            json: false,
        }
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase", default)]
pub struct Usage {
    pub input_tokens: u64,
    pub output_tokens: u64,
    pub cache_read_tokens: u64,
    pub cache_write_tokens: u64,
}

impl std::ops::AddAssign for Usage {
    fn add_assign(&mut self, o: Self) {
        self.input_tokens += o.input_tokens;
        self.output_tokens += o.output_tokens;
        self.cache_read_tokens += o.cache_read_tokens;
        self.cache_write_tokens += o.cache_write_tokens;
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum StopReason {
    EndTurn,
    ToolUse,
    MaxTokens,
    Refusal,
    /// Anthropic paused a long server-tool turn; send the conversation again to continue.
    Pause,
    Other(String),
}

#[derive(Clone, Debug)]
pub struct LlmTurn {
    pub provider: ProviderId,
    pub model: String,
    pub parts: Vec<Part>,
    pub usage: Usage,
    pub stop: StopReason,
}

impl LlmTurn {
    pub fn text(&self) -> String {
        Message { role: Role::Assistant, parts: self.parts.clone() }.text()
    }

    pub fn tool_calls(&self) -> Vec<(String, String, Value)> {
        self.parts
            .iter()
            .filter_map(|p| match p {
                Part::ToolCall { id, name, input } => {
                    Some((id.clone(), name.clone(), input.clone()))
                }
                _ => None,
            })
            .collect()
    }
}

#[derive(Debug, thiserror::Error, Clone, PartialEq, Eq)]
pub enum ProviderError {
    #[error("no API key configured")]
    NoCredentials,
    #[error("the API key was rejected")]
    Auth,
    #[error("out of credits")]
    OutOfCredits,
    #[error("model not available")]
    ModelUnavailable,
    #[error("rate limited")]
    RateLimited,
    #[error("provider overloaded")]
    Overloaded,
    #[error("request rejected ({status}): {message}")]
    BadRequest { status: u16, message: String },
    #[error("provider error ({0})")]
    Server(u16),
    #[error("network error: {0}")]
    Network(String),
    #[error("unexpected response: {0}")]
    BadResponse(String),
    #[error("cancelled")]
    Cancelled,
}

impl ProviderError {
    /// Whether the chain should try the next provider. Only a cancellation stops it.
    pub fn falls_through(&self) -> bool {
        !matches!(self, ProviderError::Cancelled)
    }
}

pub type TextSink<'a> = &'a (dyn Fn(&str) + Send + Sync);

pub trait Provider: Send + Sync {
    fn id(&self) -> ProviderId;

    fn complete<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        model: &'a str,
        req: &'a LlmRequest,
        on_text: TextSink<'a>,
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<LlmTurn, ProviderError>>;
}

/// Ordered list of (provider, model) to try.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Route(pub Vec<(ProviderId, String)>);

impl Route {
    /// Moves `provider` to the front, so a conversation sticks to whoever answered first.
    pub fn prefer(&self, provider: ProviderId) -> Route {
        let mut v = self.0.clone();
        if let Some(pos) = v.iter().position(|(p, _)| *p == provider) {
            let item = v.remove(pos);
            v.insert(0, item);
        }
        Route(v)
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChainError {
    pub attempts: Vec<(ProviderId, ProviderError)>,
}

impl ChainError {
    pub fn cancelled(&self) -> bool {
        self.attempts.iter().any(|(_, e)| *e == ProviderError::Cancelled)
    }

    pub fn none_configured(&self) -> bool {
        self.attempts.iter().all(|(_, e)| *e == ProviderError::NoCredentials)
    }
}

impl std::fmt::Display for ChainError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        if self.attempts.is_empty() {
            return write!(f, "no provider in the route");
        }
        if self.cancelled() {
            return write!(f, "cancelled");
        }
        let parts: Vec<String> = self
            .attempts
            .iter()
            .map(|(p, e)| format!("{}: {e}", p.as_str()))
            .collect();
        write!(f, "no provider could answer ({})", parts.join("; "))
    }
}

impl std::error::Error for ChainError {}

pub struct LlmChain {
    http: reqwest::Client,
    secrets: Arc<Secrets>,
    providers: HashMap<ProviderId, Arc<dyn Provider>>,
}

impl LlmChain {
    pub fn new(secrets: Arc<Secrets>) -> Result<Self, reqwest::Error> {
        let http = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(20))
            .read_timeout(Duration::from_secs(180))
            .user_agent(concat!("MADI/", env!("CARGO_PKG_VERSION")))
            .build()?;
        let mut providers: HashMap<ProviderId, Arc<dyn Provider>> = HashMap::new();
        providers.insert(ProviderId::Anthropic, Arc::new(anthropic::Anthropic));
        providers.insert(ProviderId::Nvidia, Arc::new(openai_compat::OpenAiCompat::nvidia()));
        providers.insert(ProviderId::Openai, Arc::new(openai_compat::OpenAiCompat::openai()));
        providers.insert(ProviderId::Gemini, Arc::new(gemini::Gemini));
        Ok(Self { http, secrets, providers })
    }

    /// For tests: a chain with explicit providers and keys.
    pub fn with_providers(secrets: Arc<Secrets>, providers: Vec<Arc<dyn Provider>>) -> Self {
        let map = providers.into_iter().map(|p| (p.id(), p)).collect();
        Self { http: reqwest::Client::new(), secrets, providers: map }
    }

    pub fn http(&self) -> &reqwest::Client {
        &self.http
    }

    pub fn secrets(&self) -> &Arc<Secrets> {
        &self.secrets
    }

    pub fn available(&self, provider: ProviderId) -> bool {
        self.providers.contains_key(&provider)
            && self.secrets.get_any(provider.secret_keys()).is_some()
    }

    pub async fn complete(
        &self,
        route: &Route,
        req: &LlmRequest,
        on_attempt: &(dyn Fn(ProviderId, &str) + Send + Sync),
        on_text: TextSink<'_>,
        cancel: &CancellationToken,
    ) -> Result<LlmTurn, ChainError> {
        let mut attempts = Vec::new();
        for (provider_id, model) in &route.0 {
            if cancel.is_cancelled() {
                attempts.push((*provider_id, ProviderError::Cancelled));
                break;
            }
            let Some(provider) = self.providers.get(provider_id) else {
                continue;
            };
            let Some(key) = self.secrets.get_any(provider_id.secret_keys()) else {
                attempts.push((*provider_id, ProviderError::NoCredentials));
                continue;
            };
            on_attempt(*provider_id, model);
            match provider.complete(&self.http, &key, model, req, on_text, cancel).await {
                Ok(turn) => {
                    log::info!(
                        "llm turn ok: provider={} model={} in={} out={}",
                        provider_id.as_str(),
                        model,
                        turn.usage.input_tokens,
                        turn.usage.output_tokens
                    );
                    return Ok(turn);
                }
                Err(e) => {
                    log::warn!("llm turn failed: provider={} error={e}", provider_id.as_str());
                    let stop = !e.falls_through();
                    attempts.push((*provider_id, e));
                    if stop {
                        break;
                    }
                }
            }
        }
        Err(ChainError { attempts })
    }
}

#[cfg(test)]
pub(crate) mod testing {
    //! A scripted provider for tests of the chain, the dialog loop and MAD.
    use super::*;
    use std::sync::Mutex;

    pub type Script = Box<dyn Fn(&LlmRequest) -> Result<LlmTurn, ProviderError> + Send + Sync>;

    pub struct FakeProvider {
        pub id: ProviderId,
        pub script: Script,
        pub calls: Mutex<u32>,
    }

    impl FakeProvider {
        pub fn new(id: ProviderId, script: Script) -> Arc<Self> {
            Arc::new(Self { id, script, calls: Mutex::new(0) })
        }

        pub fn calls(&self) -> u32 {
            *self.calls.lock().unwrap()
        }
    }

    impl Provider for FakeProvider {
        fn id(&self) -> ProviderId {
            self.id
        }

        fn complete<'a>(
            &'a self,
            _http: &'a reqwest::Client,
            _key: &'a str,
            model: &'a str,
            req: &'a LlmRequest,
            on_text: TextSink<'a>,
            _cancel: &'a CancellationToken,
        ) -> BoxFuture<'a, Result<LlmTurn, ProviderError>> {
            Box::pin(async move {
                *self.calls.lock().unwrap() += 1;
                let mut turn = (self.script)(req)?;
                turn.provider = self.id;
                turn.model = model.to_string();
                let text = turn.text();
                if !text.is_empty() {
                    on_text(&text);
                }
                Ok(turn)
            })
        }
    }

    pub fn text_turn(text: &str) -> LlmTurn {
        LlmTurn {
            provider: ProviderId::Nvidia,
            model: String::new(),
            parts: vec![Part::Text(text.into())],
            usage: Usage { input_tokens: 10, output_tokens: 5, ..Usage::default() },
            stop: StopReason::EndTurn,
        }
    }

    pub fn tool_turn(id: &str, name: &str, input: Value) -> LlmTurn {
        LlmTurn {
            provider: ProviderId::Nvidia,
            model: String::new(),
            parts: vec![Part::ToolCall { id: id.into(), name: name.into(), input }],
            usage: Usage { input_tokens: 10, output_tokens: 5, ..Usage::default() },
            stop: StopReason::ToolUse,
        }
    }

    pub fn secrets_with(keys: &[SecretKey]) -> Arc<Secrets> {
        let s = Secrets::memory();
        for k in keys {
            s.set(*k, "test-key-1234567890").unwrap();
        }
        Arc::new(s)
    }
}

#[cfg(test)]
mod tests {
    use super::testing::*;
    use super::*;

    fn route() -> Route {
        Route(vec![
            (ProviderId::Anthropic, "claude-opus-5-5".into()),
            (ProviderId::Nvidia, "nvidia/nemotron-3-ultra-550b-a55b".into()),
        ])
    }

    #[tokio::test]
    async fn skips_providers_without_key() {
        let a = FakeProvider::new(ProviderId::Anthropic, Box::new(|_| Ok(text_turn("A"))));
        let n = FakeProvider::new(ProviderId::Nvidia, Box::new(|_| Ok(text_turn("N"))));
        let chain = LlmChain::with_providers(
            secrets_with(&[SecretKey::NvidiaApiKey]),
            vec![a.clone(), n.clone()],
        );
        let req = LlmRequest::new("s", vec![Message::user("hi")]);
        let turn = chain
            .complete(&route(), &req, &|_, _| {}, &|_| {}, &CancellationToken::new())
            .await
            .unwrap();
        assert_eq!(turn.provider, ProviderId::Nvidia);
        assert_eq!(turn.text(), "N");
        assert_eq!(a.calls(), 0);
    }

    #[tokio::test]
    async fn falls_through_on_credits_and_reports_all_failures() {
        let a = FakeProvider::new(
            ProviderId::Anthropic,
            Box::new(|_| Err(ProviderError::OutOfCredits)),
        );
        let n = FakeProvider::new(ProviderId::Nvidia, Box::new(|_| Err(ProviderError::RateLimited)));
        let chain = LlmChain::with_providers(
            secrets_with(&[SecretKey::AnthropicApiKey, SecretKey::NvidiaApiKey]),
            vec![a, n],
        );
        let req = LlmRequest::new("s", vec![Message::user("hi")]);
        let err = chain
            .complete(&route(), &req, &|_, _| {}, &|_| {}, &CancellationToken::new())
            .await
            .unwrap_err();
        assert_eq!(err.attempts.len(), 2);
        assert!(err.to_string().contains("out of credits"));
        assert!(!err.none_configured());
    }

    #[tokio::test]
    async fn cancellation_stops_the_chain() {
        let chain = LlmChain::with_providers(secrets_with(&[]), vec![]);
        let cancel = CancellationToken::new();
        cancel.cancel();
        let req = LlmRequest::new("s", vec![Message::user("hi")]);
        let err = chain.complete(&route(), &req, &|_, _| {}, &|_| {}, &cancel).await.unwrap_err();
        assert!(err.cancelled());
    }

    #[test]
    fn route_prefer_moves_provider_first() {
        let r = route().prefer(ProviderId::Nvidia);
        assert_eq!(r.0[0].0, ProviderId::Nvidia);
        assert_eq!(r.0.len(), 2);
    }
}
