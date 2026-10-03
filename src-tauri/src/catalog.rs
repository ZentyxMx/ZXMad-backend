//! Closed list of text models, verified on 2026-10-03 (see docs/verificacion-2026-10-03.md).
//! The TypeScript mirror lives in `src/lib/catalog.ts`; a test compares both lists.
//! Prices are USD per million tokens. NVIDIA's hosted API catalog is a free trial, so 0.

use serde::Serialize;

use crate::llm::ProviderId;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum Purpose {
    /// Planning, synthesis and hard reasoning.
    Plan,
    /// Everyday chat.
    Chat,
    /// Fast, cheap sub-tasks.
    Work,
    /// Writing and fixing code.
    Code,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct TextModel {
    pub id: &'static str,
    pub provider: ProviderId,
    pub label: &'static str,
    pub input_usd: f64,
    pub output_usd: f64,
}

const fn m(id: &'static str, provider: ProviderId, label: &'static str, input_usd: f64, output_usd: f64) -> TextModel {
    TextModel { id, provider, label, input_usd, output_usd }
}

use ProviderId::{Anthropic, Gemini, Nvidia, Openai};

pub const TEXT_MODELS: &[TextModel] = &[
    m("claude-opus-5-5", Anthropic, "Claude Opus 5.5", 4.0, 20.0),
    m("claude-sonnet-5-5", Anthropic, "Claude Sonnet 5.5", 2.0, 10.0),
    m("claude-haiku-4-5", Anthropic, "Claude Haiku 4.5", 1.0, 5.0),
    m("claude-fable-5-1", Anthropic, "Claude Fable 5.1", 10.0, 50.0),
    m("gpt-6-astra", Openai, "GPT-6 Astra", 10.0, 50.0),
    m("gpt-6.1-sol", Openai, "GPT-6.1 Sol", 2.0, 10.0),
    m("gpt-6-sol", Openai, "GPT-6 Sol", 2.0, 10.0),
    m("gpt-6-luna", Openai, "GPT-6 Luna", 0.10, 0.50),
    m("gemini-3.1-pro-preview", Gemini, "Gemini 3.1 Pro (preview)", 2.0, 12.0),
    m("gemini-3.8-flash", Gemini, "Gemini 3.8 Flash", 0.75, 3.75),
    m("gemini-3.5-flash-lite", Gemini, "Gemini 3.5 Flash-Lite", 0.30, 2.50),
    m("nvidia/nemotron-3-ultra-550b-a55b", Nvidia, "Nemotron 3 Ultra 550B", 0.0, 0.0),
    m("nvidia/nemotron-3-super-120b-a12b", Nvidia, "Nemotron 3 Super 120B", 0.0, 0.0),
    m("nvidia/nemotron-3.5-lightning-30b-a3b", Nvidia, "Nemotron 3.5 Lightning 30B", 0.0, 0.0),
    m("moonshotai/kimi-k3", Nvidia, "Kimi K3", 0.0, 0.0),
    m("z-ai/glm-5.3", Nvidia, "GLM 5.3", 0.0, 0.0),
    m("z-ai/glm-5.3-flash", Nvidia, "GLM 5.3 Flash", 0.0, 0.0),
    m("deepseek-ai/deepseek-v4.1-flash", Nvidia, "DeepSeek V4.1 Flash", 0.0, 0.0),
    m("poolside/laguna-xs-2.1", Nvidia, "Poolside Laguna XS 2.1", 0.0, 0.0),
    m("meta/muse-glimmer-30b", Nvidia, "Muse Glimmer 30B", 0.0, 0.0),
    m("google/gemma-4-31b-it", Nvidia, "Gemma 4 31B", 0.0, 0.0),
    m("openai/gpt-oss-20b", Nvidia, "gpt-oss 20B", 0.0, 0.0),
];

pub fn find(provider: ProviderId, id: &str) -> Option<&'static TextModel> {
    TEXT_MODELS.iter().find(|m| m.provider == provider && m.id == id)
}

pub fn models_of(provider: ProviderId) -> impl Iterator<Item = &'static TextModel> {
    TEXT_MODELS.iter().filter(move |m| m.provider == provider)
}

/// Default model of a provider for a purpose. `None` when the provider has no models yet.
pub fn default_model(provider: ProviderId, purpose: Purpose) -> Option<&'static str> {
    let id = match (provider, purpose) {
        (Anthropic, Purpose::Plan | Purpose::Chat | Purpose::Code) => "claude-opus-5-5",
        (Anthropic, Purpose::Work) => "claude-sonnet-5-5",
        (Nvidia, Purpose::Plan) => "nvidia/nemotron-3-ultra-550b-a55b",
        (Nvidia, Purpose::Chat) => "nvidia/nemotron-3-super-120b-a12b",
        (Nvidia, Purpose::Work) => "nvidia/nemotron-3.5-lightning-30b-a3b",
        (Nvidia, Purpose::Code) => "poolside/laguna-xs-2.1",
        // Astra plans without tools; Chat Completions only allows tools on Sol/Luna.
        (Openai, Purpose::Plan) => "gpt-6-astra",
        (Openai, Purpose::Chat | Purpose::Code) => "gpt-6-sol",
        (Openai, Purpose::Work) => "gpt-6-luna",
        (Gemini, Purpose::Plan) => "gemini-3.1-pro-preview",
        (Gemini, Purpose::Chat | Purpose::Code) => "gemini-3.8-flash",
        (Gemini, Purpose::Work) => "gemini-3.5-flash-lite",
    };
    Some(id)
}

/// OpenAI models that accept tools on Chat Completions (with `reasoning_effort: "none"`).
/// GPT-6 Astra and GPT-6.1 Sol require the Responses API for tools.
pub fn openai_chat_tools(model: &str) -> bool {
    !matches!(model, "gpt-6-astra" | "gpt-6.1-sol")
}

/// NVIDIA Nemotron models switch reasoning with `chat_template_kwargs.enable_thinking`.
pub fn nvidia_thinking_switch(model: &str) -> bool {
    model.starts_with("nvidia/nemotron")
}

/// Estimated cost in USD of a model call.
pub fn cost_usd(provider: ProviderId, model: &str, usage: &crate::llm::Usage) -> f64 {
    let Some(m) = find(provider, model) else {
        return 0.0;
    };
    let per = 1_000_000.0;
    (usage.input_tokens as f64 * m.input_usd
        + usage.cache_read_tokens as f64 * m.input_usd * 0.1
        + usage.cache_write_tokens as f64 * m.input_usd * 1.25
        + usage.output_tokens as f64 * m.output_usd)
        / per
}

pub fn anthropic_supports_effort(model: &str) -> bool {
    !model.starts_with("claude-haiku")
}

/// Web search tool version per model. The dynamic-filtering variant needs Opus/Sonnet 4.6+.
pub fn anthropic_web_search_type(model: &str) -> Option<&'static str> {
    match model {
        "claude-opus-5-5" | "claude-sonnet-5-5" => Some("web_search_20260209"),
        "claude-haiku-4-5" | "claude-fable-5-1" => Some("web_search_20250305"),
        _ => None,
    }
}

/// Models that get server-side refusal fallbacks (`fallbacks: "default"`).
pub fn anthropic_server_fallback(model: &str) -> bool {
    matches!(model, "claude-opus-5-5" | "claude-sonnet-5-5" | "claude-fable-5-1")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::Usage;

    #[test]
    fn ids_are_unique_and_defaults_exist() {
        let mut ids: Vec<_> = TEXT_MODELS.iter().map(|m| (m.provider, m.id)).collect();
        ids.sort_by(|a, b| a.1.cmp(b.1));
        ids.dedup();
        assert_eq!(ids.len(), TEXT_MODELS.len());
        for p in ProviderId::ALL {
            for purpose in [Purpose::Plan, Purpose::Chat, Purpose::Work, Purpose::Code] {
                let id = default_model(p, purpose).unwrap();
                assert!(find(p, id).is_some(), "{id}");
            }
        }
    }

    #[test]
    fn costs() {
        let u = Usage { input_tokens: 1_000_000, output_tokens: 100_000, ..Usage::default() };
        assert!((cost_usd(Anthropic, "claude-opus-5-5", &u) - 6.0).abs() < 1e-9);
        assert_eq!(cost_usd(Nvidia, "nvidia/nemotron-3-ultra-550b-a55b", &u), 0.0);
        assert_eq!(cost_usd(Anthropic, "unknown", &u), 0.0);
    }
}
