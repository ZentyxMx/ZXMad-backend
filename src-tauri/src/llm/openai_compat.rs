//! OpenAI-style Chat Completions with SSE streaming. Serves OpenAI and NVIDIA's API catalog
//! (`integrate.api.nvidia.com`), which speaks the same protocol.
//!
//! Reasoning that a model returns in `reasoning_content` is kept as an opaque part and sent
//! back on the next turn (some models require it for multi-turn tool calls); `<think>` blocks
//! written inline are hidden from the visible text.

use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use super::http::{json as parse_json, stream_sse};
use super::think::ThinkFilter;
use super::{
    Effort, LlmRequest, LlmTurn, Message, Part, Provider, ProviderError, ProviderId, Role,
    StopReason, TextSink, Usage,
};
use crate::catalog;

#[derive(Clone, Copy, PartialEq, Eq)]
enum Flavor {
    OpenAi,
    Nvidia,
}

pub struct OpenAiCompat {
    id: ProviderId,
    base_url: &'static str,
    flavor: Flavor,
}

impl OpenAiCompat {
    pub fn openai() -> Self {
        Self { id: ProviderId::Openai, base_url: "https://api.openai.com/v1", flavor: Flavor::OpenAi }
    }

    pub fn nvidia() -> Self {
        Self {
            id: ProviderId::Nvidia,
            base_url: "https://integrate.api.nvidia.com/v1",
            flavor: Flavor::Nvidia,
        }
    }

    /// Requests this model cannot serve on Chat Completions are refused before sending, so
    /// the chain moves on to the next provider.
    fn check(&self, model: &str, req: &LlmRequest) -> Result<(), ProviderError> {
        if self.flavor == Flavor::OpenAi && !req.tools.is_empty() && !catalog::openai_chat_tools(model) {
            return Err(ProviderError::BadRequest {
                status: 0,
                message: format!("{model} needs the Responses API for tools"),
            });
        }
        Ok(())
    }

    pub fn build_body(&self, model: &str, req: &LlmRequest) -> Value {
        let mut system = req.system.clone();
        if req.json {
            system.push_str(
                "\n\nAnswer with a single JSON object and nothing else: no prose, no code fences.",
            );
        }
        let mut msgs = vec![json!({ "role": "system", "content": system })];
        for m in &req.messages {
            msgs.extend(self.message(m));
        }
        let mut body = json!({
            "model": model,
            "messages": msgs,
            "stream": true,
            "stream_options": { "include_usage": true },
        });
        if let Some(obj) = body.as_object_mut() {
            match self.flavor {
                Flavor::OpenAi => {
                    obj.insert("max_completion_tokens".into(), json!(req.max_tokens));
                    // Since GPT-5.4, tools on Chat Completions require reasoning effort "none".
                    let effort = if req.tools.is_empty() { req.effort.as_str() } else { "none" };
                    obj.insert("reasoning_effort".into(), json!(effort));
                }
                Flavor::Nvidia => {
                    obj.insert("max_tokens".into(), json!(req.max_tokens.min(32_768)));
                    if catalog::nvidia_thinking_switch(model) {
                        obj.insert(
                            "chat_template_kwargs".into(),
                            json!({ "enable_thinking": req.effort != Effort::Low }),
                        );
                    }
                }
            }
            if !req.tools.is_empty() {
                let tools: Vec<Value> = req
                    .tools
                    .iter()
                    .map(|t| {
                        json!({
                            "type": "function",
                            "function": {
                                "name": t.name,
                                "description": t.description,
                                "parameters": t.schema,
                            }
                        })
                    })
                    .collect();
                obj.insert("tools".into(), Value::Array(tools));
                obj.insert("tool_choice".into(), json!("auto"));
            } else if req.json && self.flavor == Flavor::OpenAi {
                obj.insert("response_format".into(), json!({ "type": "json_object" }));
            }
        }
        body
    }

    fn message(&self, m: &Message) -> Vec<Value> {
        match m.role {
            Role::User => {
                let mut out = Vec::new();
                for p in &m.parts {
                    if let Part::ToolResult { call_id, content, .. } = p {
                        out.push(json!({ "role": "tool", "tool_call_id": call_id, "content": content }));
                    }
                }
                let text = m.text();
                if !text.is_empty() {
                    out.push(json!({ "role": "user", "content": text }));
                }
                out
            }
            Role::Assistant => {
                let calls: Vec<Value> = m
                    .parts
                    .iter()
                    .filter_map(|p| match p {
                        Part::ToolCall { id, name, input } => Some(json!({
                            "id": id,
                            "type": "function",
                            "function": {
                                "name": name,
                                "arguments": if input.is_object() { input.to_string() } else { "{}".into() },
                            }
                        })),
                        _ => None,
                    })
                    .collect();
                let text = m.text();
                let mut msg = json!({
                    "role": "assistant",
                    "content": if text.is_empty() { Value::Null } else { Value::String(text) },
                });
                if let Some(obj) = msg.as_object_mut() {
                    if !calls.is_empty() {
                        obj.insert("tool_calls".into(), Value::Array(calls));
                    }
                    if let Some(r) = m
                        .opaque(self.id)
                        .and_then(|v| v.get("reasoning_content"))
                        .filter(|r| r.as_str().is_some_and(|s| !s.is_empty()))
                    {
                        obj.insert("reasoning_content".into(), r.clone());
                    }
                }
                vec![msg]
            }
        }
    }
}

impl Provider for OpenAiCompat {
    fn id(&self) -> ProviderId {
        self.id
    }

    fn complete<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        model: &'a str,
        req: &'a LlmRequest,
        on_text: TextSink<'a>,
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<LlmTurn, ProviderError>> {
        Box::pin(async move {
            self.check(model, req)?;
            let body = self.build_body(model, req);
            let builder = http
                .post(format!("{}/chat/completions", self.base_url))
                .bearer_auth(key)
                .header("accept", "text/event-stream")
                .json(&body);
            let mut acc = ChunkAccumulator::default();
            stream_sse(builder, cancel, |event| {
                if event.data.trim() == "[DONE]" {
                    return Ok(false);
                }
                acc.apply(&parse_json(&event.data)?, on_text)?;
                Ok(true)
            })
            .await?;
            acc.finish(self.id, model)
        })
    }
}

#[derive(Default)]
struct PendingCall {
    id: String,
    name: String,
    arguments: String,
}

#[derive(Default)]
pub struct ChunkAccumulator {
    text: String,
    reasoning: String,
    filter: ThinkFilter,
    calls: Vec<PendingCall>,
    finish: Option<String>,
    usage: Usage,
}

impl ChunkAccumulator {
    pub fn apply(&mut self, chunk: &Value, on_text: TextSink<'_>) -> Result<(), ProviderError> {
        if let Some(err) = chunk.get("error") {
            let msg = err.get("message").and_then(Value::as_str).unwrap_or("stream error");
            return Err(ProviderError::BadResponse(super::http::error_message(msg)));
        }
        if let Some(u) = chunk.get("usage").filter(|u| u.is_object()) {
            self.usage.input_tokens = u.get("prompt_tokens").and_then(Value::as_u64).unwrap_or(0);
            self.usage.output_tokens =
                u.get("completion_tokens").and_then(Value::as_u64).unwrap_or(0);
            self.usage.cache_read_tokens = u
                .pointer("/prompt_tokens_details/cached_tokens")
                .and_then(Value::as_u64)
                .unwrap_or(0);
        }
        let Some(choice) = chunk.get("choices").and_then(|c| c.get(0)) else {
            return Ok(());
        };
        if let Some(f) = choice.get("finish_reason").and_then(Value::as_str) {
            self.finish = Some(f.to_string());
        }
        let Some(delta) = choice.get("delta") else {
            return Ok(());
        };
        if let Some(r) = delta.get("reasoning_content").and_then(Value::as_str) {
            self.reasoning.push_str(r);
        }
        if let Some(t) = delta.get("content").and_then(Value::as_str) {
            let visible = self.filter.push(t);
            if !visible.is_empty() {
                self.text.push_str(&visible);
                on_text(&visible);
            }
        }
        if let Some(calls) = delta.get("tool_calls").and_then(Value::as_array) {
            for c in calls {
                let idx = c
                    .get("index")
                    .and_then(Value::as_u64)
                    .and_then(|i| usize::try_from(i).ok())
                    .unwrap_or(self.calls.len().saturating_sub(1))
                    .min(64);
                if self.calls.len() <= idx {
                    self.calls.resize_with(idx + 1, PendingCall::default);
                }
                let pending = &mut self.calls[idx];
                if let Some(id) = c.get("id").and_then(Value::as_str)
                    && pending.id.is_empty()
                {
                    pending.id = id.to_string();
                }
                if let Some(name) = c.pointer("/function/name").and_then(Value::as_str) {
                    if pending.name.is_empty() {
                        pending.name = name.to_string();
                    } else if !pending.name.ends_with(name) {
                        pending.name.push_str(name);
                    }
                }
                if let Some(args) = c.pointer("/function/arguments").and_then(Value::as_str) {
                    pending.arguments.push_str(args);
                }
            }
        }
        Ok(())
    }

    pub fn finish(mut self, provider: ProviderId, model: &str) -> Result<LlmTurn, ProviderError> {
        let rest = self.filter.finish();
        self.text.push_str(&rest);
        let mut parts = Vec::new();
        let text = self.text.trim_start().to_string();
        if !text.is_empty() {
            parts.push(Part::Text(text));
        }
        for (i, c) in self.calls.into_iter().enumerate().filter(|(_, c)| !c.name.is_empty()) {
            let input = if c.arguments.trim().is_empty() {
                json!({})
            } else {
                serde_json::from_str::<Value>(&c.arguments)
                    .ok()
                    .filter(Value::is_object)
                    .unwrap_or(Value::Null)
            };
            let id = if c.id.is_empty() { format!("call_{i}") } else { c.id };
            parts.push(Part::ToolCall { id, name: c.name, input });
        }
        if !self.reasoning.is_empty() {
            parts.push(Part::Opaque {
                provider,
                value: json!({ "reasoning_content": self.reasoning }),
            });
        }
        if parts.is_empty() {
            return Err(ProviderError::BadResponse("empty response".into()));
        }
        let has_calls = parts.iter().any(|p| matches!(p, Part::ToolCall { .. }));
        let stop = match self.finish.as_deref() {
            Some("tool_calls") | Some("function_call") => StopReason::ToolUse,
            _ if has_calls => StopReason::ToolUse,
            Some("length") => StopReason::MaxTokens,
            Some("content_filter") => StopReason::Refusal,
            Some("stop") | None => StopReason::EndTurn,
            Some(other) => StopReason::Other(other.to_string()),
        };
        Ok(LlmTurn { provider, model: model.to_string(), parts, usage: self.usage, stop })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::ToolSpec;
    use std::sync::Mutex;

    fn run(chunks: &[Value]) -> (LlmTurn, String) {
        let seen = Mutex::new(String::new());
        let sink = |t: &str| seen.lock().unwrap().push_str(t);
        let mut acc = ChunkAccumulator::default();
        for c in chunks {
            acc.apply(c, &sink).unwrap();
        }
        let text = seen.lock().unwrap().clone();
        (acc.finish(ProviderId::Nvidia, "m").unwrap(), text)
    }

    #[test]
    fn accumulates_text_tool_calls_and_usage() {
        let (turn, streamed) = run(&[
            json!({"choices":[{"index":0,"delta":{"role":"assistant","content":"Hola"}}]}),
            json!({"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"id":"call_a","type":"function","function":{"name":"read_file","arguments":"{\"pa"}}]}}]}),
            json!({"choices":[{"index":0,"delta":{"tool_calls":[{"index":0,"function":{"arguments":"th\":\"a.rs\"}"}}]},"finish_reason":"tool_calls"}]}),
            json!({"choices":[],"usage":{"prompt_tokens":30,"completion_tokens":9}}),
        ]);
        assert_eq!(streamed, "Hola");
        assert_eq!(turn.stop, StopReason::ToolUse);
        assert_eq!(turn.tool_calls()[0], ("call_a".into(), "read_file".into(), json!({"path":"a.rs"})));
        assert_eq!(turn.usage.input_tokens, 30);
        assert_eq!(turn.usage.output_tokens, 9);
    }

    #[test]
    fn hides_think_tags_and_keeps_reasoning_opaque() {
        let (turn, streamed) = run(&[
            json!({"choices":[{"delta":{"reasoning_content":"pienso"}}]}),
            json!({"choices":[{"delta":{"content":"<think>oculto</think>Respuesta"}}]}),
            json!({"choices":[{"delta":{},"finish_reason":"stop"}]}),
        ]);
        assert_eq!(streamed, "Respuesta");
        assert_eq!(turn.text(), "Respuesta");
        assert!(turn.parts.iter().any(|p| matches!(p, Part::Opaque { .. })));
    }

    #[test]
    fn invalid_arguments_become_null_input() {
        let (turn, _) = run(&[json!({"choices":[{"delta":{"tool_calls":[{"index":0,"function":{"name":"x","arguments":"{bad"}}]},"finish_reason":"tool_calls"}]})]);
        let call = &turn.tool_calls()[0];
        assert_eq!(call.0, "call_0");
        assert_eq!(call.2, Value::Null);
    }

    #[test]
    fn body_shapes_for_nvidia_and_openai() {
        let mut req = LlmRequest::new("sys", vec![
            Message::user("hola"),
            Message {
                role: Role::Assistant,
                parts: vec![
                    Part::ToolCall { id: "c1".into(), name: "read_file".into(), input: json!({"path":"a"}) },
                    Part::Opaque { provider: ProviderId::Nvidia, value: json!({"reasoning_content":"r"}) },
                ],
            },
            Message {
                role: Role::User,
                parts: vec![Part::ToolResult { call_id: "c1".into(), name: "read_file".into(), content: "x".into(), is_error: false }],
            },
        ]);
        req.tools = vec![ToolSpec { name: "read_file".into(), description: "d".into(), schema: json!({"type":"object"}) }];
        let nv = OpenAiCompat::nvidia().build_body("nvidia/nemotron-3-ultra-550b-a55b", &req);
        assert_eq!(nv["max_tokens"], 16000);
        assert_eq!(nv["chat_template_kwargs"]["enable_thinking"], true);
        assert_eq!(nv["stream"], true);
        assert_eq!(nv["messages"][0]["role"], "system");
        assert_eq!(nv["messages"][2]["tool_calls"][0]["function"]["arguments"], "{\"path\":\"a\"}");
        assert_eq!(nv["messages"][2]["reasoning_content"], "r");
        assert_eq!(nv["messages"][3]["role"], "tool");
        let oa = OpenAiCompat::openai().build_body("gpt-6-sol", &req);
        assert_eq!(oa["max_completion_tokens"], 16000);
        assert_eq!(oa["reasoning_effort"], "none");
        assert!(OpenAiCompat::openai().check("gpt-6-astra", &req).is_err());
        assert!(OpenAiCompat::openai().check("gpt-6-sol", &req).is_ok());
        // Reasoning from another provider is not replayed.
        assert!(oa["messages"][2].get("reasoning_content").is_none());
        req.tools.clear();
        req.json = true;
        let oa = OpenAiCompat::openai().build_body("gpt-6-astra", &req);
        assert_eq!(oa["response_format"]["type"], "json_object");
        assert_eq!(oa["reasoning_effort"], "medium");
        assert!(OpenAiCompat::nvidia().build_body("m", &req).get("response_format").is_none());
    }
}
