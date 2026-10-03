//! Anthropic Messages API over raw HTTP (Rust has no official SDK), streamed with SSE.
//!
//! Every content block is rebuilt from the stream and kept verbatim as an opaque part, so the
//! next request replays thinking blocks, signatures and server tool results unchanged, as the
//! API requires. Client tools stream their input eagerly; invalid input becomes a tool error.

use futures_util::future::BoxFuture;
use serde_json::{Map, Value, json};
use tokio_util::sync::CancellationToken;

use super::http::{json as parse_json, stream_sse};
use super::{
    LlmRequest, LlmTurn, Message, Part, Provider, ProviderError, ProviderId, Role, StopReason,
    TextSink, Usage,
};
use crate::catalog;

const URL: &str = "https://api.anthropic.com/v1/messages";
const VERSION: &str = "2023-06-01";
const FALLBACK_BETA: &str = "server-side-fallback-2026-07-01";

pub struct Anthropic;

impl Provider for Anthropic {
    fn id(&self) -> ProviderId {
        ProviderId::Anthropic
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
            let body = build_body(model, req);
            let mut builder = http
                .post(URL)
                .header("x-api-key", key)
                .header("anthropic-version", VERSION)
                .header("content-type", "application/json");
            if catalog::anthropic_server_fallback(model) {
                builder = builder.header("anthropic-beta", FALLBACK_BETA);
            }
            let mut acc = StreamAccumulator::default();
            stream_sse(builder.json(&body), cancel, |event| {
                let data = parse_json(&event.data)?;
                acc.apply(&data, on_text)
            })
            .await?;
            acc.finish(model)
        })
    }
}

pub fn build_body(model: &str, req: &LlmRequest) -> Value {
    let mut tools: Vec<Value> = req
        .tools
        .iter()
        .map(|t| {
            json!({
                "name": t.name,
                "description": t.description,
                "input_schema": t.schema,
                "eager_input_streaming": true,
            })
        })
        .collect();
    if req.web_search
        && let Some(kind) = catalog::anthropic_web_search_type(model)
    {
        tools.push(json!({ "type": kind, "name": "web_search", "max_uses": 5 }));
    }
    let mut system = req.system.clone();
    if req.json {
        system.push_str(
            "\n\nAnswer with a single JSON object and nothing else: no prose, no code fences.",
        );
    }
    let mut body = json!({
        "model": model,
        "max_tokens": req.max_tokens,
        "stream": true,
        "system": system,
        "messages": messages(&req.messages),
        "cache_control": { "type": "ephemeral" },
    });
    if let Some(obj) = body.as_object_mut() {
        if !tools.is_empty() {
            obj.insert("tools".into(), Value::Array(tools));
        }
        if catalog::anthropic_supports_effort(model) {
            obj.insert("output_config".into(), json!({ "effort": req.effort.as_str() }));
        }
        if catalog::anthropic_server_fallback(model) {
            obj.insert("fallbacks".into(), json!("default"));
        }
    }
    body
}

fn messages(msgs: &[Message]) -> Vec<Value> {
    msgs.iter()
        .filter_map(|m| {
            let content: Vec<Value> = match m.role {
                Role::Assistant => match m.opaque(ProviderId::Anthropic) {
                    Some(Value::Array(raw)) => raw.clone(),
                    _ => m
                        .parts
                        .iter()
                        .filter_map(|p| match p {
                            Part::Text(t) if !t.is_empty() => Some(json!({"type":"text","text":t})),
                            Part::ToolCall { id, name, input } => Some(json!({
                                "type": "tool_use", "id": id, "name": name,
                                "input": if input.is_object() { input.clone() } else { json!({}) },
                            })),
                            _ => None,
                        })
                        .collect(),
                },
                Role::User => m
                    .parts
                    .iter()
                    .filter_map(|p| match p {
                        Part::Text(t) if !t.is_empty() => Some(json!({"type":"text","text":t})),
                        Part::ToolResult { call_id, content, is_error, .. } => Some(json!({
                            "type": "tool_result", "tool_use_id": call_id,
                            "content": content, "is_error": is_error,
                        })),
                        _ => None,
                    })
                    .collect(),
            };
            if content.is_empty() {
                return None;
            }
            let role = if m.role == Role::User { "user" } else { "assistant" };
            Some(json!({ "role": role, "content": content }))
        })
        .collect()
}

/// Rebuilds content blocks from stream events.
#[derive(Default)]
pub struct StreamAccumulator {
    blocks: Vec<Value>,
    partial_json: Vec<Option<String>>,
    usage: Usage,
    stop: Option<String>,
}

impl StreamAccumulator {
    /// Applies one event. Returns `Ok(false)` at `message_stop`.
    pub fn apply(&mut self, data: &Value, on_text: TextSink<'_>) -> Result<bool, ProviderError> {
        let kind = data.get("type").and_then(Value::as_str).unwrap_or("");
        match kind {
            "message_start" => {
                if let Some(u) = data.pointer("/message/usage") {
                    self.usage.input_tokens = u64_at(u, "input_tokens");
                    self.usage.cache_read_tokens = u64_at(u, "cache_read_input_tokens");
                    self.usage.cache_write_tokens = u64_at(u, "cache_creation_input_tokens");
                    self.usage.output_tokens = u64_at(u, "output_tokens");
                }
            }
            "content_block_start" => {
                let idx = index(data)?;
                let block = data.get("content_block").cloned().unwrap_or_else(|| json!({}));
                let streams_input = matches!(
                    block.get("type").and_then(Value::as_str),
                    Some("tool_use" | "server_tool_use")
                );
                if self.blocks.len() <= idx {
                    self.blocks.resize(idx + 1, Value::Null);
                    self.partial_json.resize(idx + 1, None);
                }
                self.blocks[idx] = block;
                self.partial_json[idx] = streams_input.then(String::new);
            }
            "content_block_delta" => {
                let idx = index(data)?;
                let delta = data.get("delta").cloned().unwrap_or(Value::Null);
                let Some(block) = self.blocks.get_mut(idx).and_then(Value::as_object_mut) else {
                    return Err(ProviderError::BadResponse("delta before block start".into()));
                };
                match delta.get("type").and_then(Value::as_str).unwrap_or("") {
                    "text_delta" => {
                        let t = delta.get("text").and_then(Value::as_str).unwrap_or("");
                        append_str(block, "text", t);
                        on_text(t);
                    }
                    "input_json_delta" => {
                        let t = delta.get("partial_json").and_then(Value::as_str).unwrap_or("");
                        if let Some(Some(buf)) = self.partial_json.get_mut(idx) {
                            buf.push_str(t);
                        }
                    }
                    "thinking_delta" => {
                        let t = delta.get("thinking").and_then(Value::as_str).unwrap_or("");
                        append_str(block, "thinking", t);
                    }
                    "signature_delta" => {
                        if let Some(sig) = delta.get("signature") {
                            block.insert("signature".into(), sig.clone());
                        }
                    }
                    "citations_delta" => {
                        if let Some(c) = delta.get("citation") {
                            let list = block.entry("citations").or_insert_with(|| json!([]));
                            if let Some(arr) = list.as_array_mut() {
                                arr.push(c.clone());
                            }
                        }
                    }
                    _ => {}
                }
            }
            "content_block_stop" => {
                let idx = index(data)?;
                if let Some(Some(raw)) = self.partial_json.get_mut(idx).map(Option::take) {
                    let input = if raw.trim().is_empty() {
                        Some(json!({}))
                    } else {
                        serde_json::from_str::<Value>(&raw).ok().filter(Value::is_object)
                    };
                    if let Some(block) = self.blocks.get_mut(idx).and_then(Value::as_object_mut) {
                        match input {
                            Some(v) => {
                                block.insert("input".into(), v);
                            }
                            None => {
                                // Replay a valid object; the neutral part marks the input invalid.
                                block.insert("input".into(), json!({}));
                                block.insert("__invalid_input".into(), Value::Bool(true));
                            }
                        }
                    }
                }
            }
            "message_delta" => {
                if let Some(s) = data.pointer("/delta/stop_reason").and_then(Value::as_str) {
                    self.stop = Some(s.to_string());
                }
                if let Some(u) = data.get("usage") {
                    let out = u64_at(u, "output_tokens");
                    if out > 0 {
                        self.usage.output_tokens = out;
                    }
                }
            }
            "message_stop" => return Ok(false),
            "error" => {
                let t = data.pointer("/error/type").and_then(Value::as_str).unwrap_or("");
                return Err(match t {
                    "overloaded_error" => ProviderError::Overloaded,
                    "rate_limit_error" => ProviderError::RateLimited,
                    "authentication_error" | "permission_error" => ProviderError::Auth,
                    "billing_error" => ProviderError::OutOfCredits,
                    _ => ProviderError::BadResponse(format!("stream error {t}")),
                });
            }
            _ => {}
        }
        Ok(true)
    }

    pub fn finish(self, model: &str) -> Result<LlmTurn, ProviderError> {
        let mut parts = Vec::new();
        let mut raw = Vec::new();
        for mut block in self.blocks.into_iter().filter(|b| !b.is_null()) {
            let invalid = block
                .as_object_mut()
                .and_then(|o| o.remove("__invalid_input"))
                .is_some();
            match block.get("type").and_then(Value::as_str) {
                Some("text") => {
                    let t = block.get("text").and_then(Value::as_str).unwrap_or("");
                    parts.push(Part::Text(t.to_string()));
                }
                Some("tool_use") => {
                    let id = block.get("id").and_then(Value::as_str).unwrap_or("").to_string();
                    let name = block.get("name").and_then(Value::as_str).unwrap_or("").to_string();
                    let input = if invalid {
                        Value::Null
                    } else {
                        block.get("input").cloned().unwrap_or_else(|| json!({}))
                    };
                    parts.push(Part::ToolCall { id, name, input });
                }
                _ => {}
            }
            raw.push(block);
        }
        if raw.is_empty() {
            return Err(ProviderError::BadResponse("empty response".into()));
        }
        parts.push(Part::Opaque { provider: ProviderId::Anthropic, value: Value::Array(raw) });
        let stop = match self.stop.as_deref() {
            Some("end_turn") | Some("stop_sequence") | None => StopReason::EndTurn,
            Some("tool_use") => StopReason::ToolUse,
            Some("max_tokens") => StopReason::MaxTokens,
            Some("refusal") => StopReason::Refusal,
            Some("pause_turn") => StopReason::Pause,
            Some(other) => StopReason::Other(other.to_string()),
        };
        Ok(LlmTurn {
            provider: ProviderId::Anthropic,
            model: model.to_string(),
            parts,
            usage: self.usage,
            stop,
        })
    }
}

fn index(data: &Value) -> Result<usize, ProviderError> {
    data.get("index")
        .and_then(Value::as_u64)
        .and_then(|i| usize::try_from(i).ok())
        .filter(|i| *i < 4096)
        .ok_or_else(|| ProviderError::BadResponse("missing block index".into()))
}

fn u64_at(v: &Value, key: &str) -> u64 {
    v.get(key).and_then(Value::as_u64).unwrap_or(0)
}

fn append_str(block: &mut Map<String, Value>, key: &str, t: &str) {
    let entry = block.entry(key).or_insert_with(|| Value::String(String::new()));
    if let Value::String(s) = entry {
        s.push_str(t);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::{Effort, ToolSpec};
    use std::sync::Mutex;

    fn feed(events: &[Value]) -> (LlmTurn, String) {
        let seen = Mutex::new(String::new());
        let sink = |t: &str| seen.lock().unwrap().push_str(t);
        let mut acc = StreamAccumulator::default();
        for e in events {
            if !acc.apply(e, &sink).unwrap() {
                break;
            }
        }
        let text = seen.lock().unwrap().clone();
        (acc.finish("claude-opus-5-5").unwrap(), text)
    }

    #[test]
    fn rebuilds_text_thinking_and_tool_use() {
        let (turn, streamed) = feed(&[
            json!({"type":"message_start","message":{"usage":{"input_tokens":12,"cache_read_input_tokens":3,"output_tokens":1}}}),
            json!({"type":"content_block_start","index":0,"content_block":{"type":"thinking","thinking":""}}),
            json!({"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"hmm"}}),
            json!({"type":"content_block_delta","index":0,"delta":{"type":"signature_delta","signature":"sig"}}),
            json!({"type":"content_block_stop","index":0}),
            json!({"type":"content_block_start","index":1,"content_block":{"type":"text","text":""}}),
            json!({"type":"content_block_delta","index":1,"delta":{"type":"text_delta","text":"Voy a leer"}}),
            json!({"type":"content_block_stop","index":1}),
            json!({"type":"content_block_start","index":2,"content_block":{"type":"tool_use","id":"toolu_1","name":"read_file","input":{}}}),
            json!({"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"{\"path\":"}}),
            json!({"type":"content_block_delta","index":2,"delta":{"type":"input_json_delta","partial_json":"\"src/a.rs\"}"}}),
            json!({"type":"content_block_stop","index":2}),
            json!({"type":"message_delta","delta":{"stop_reason":"tool_use"},"usage":{"output_tokens":40}}),
            json!({"type":"message_stop"}),
        ]);
        assert_eq!(streamed, "Voy a leer");
        assert_eq!(turn.stop, StopReason::ToolUse);
        assert_eq!(turn.usage.input_tokens, 12);
        assert_eq!(turn.usage.cache_read_tokens, 3);
        assert_eq!(turn.usage.output_tokens, 40);
        assert_eq!(turn.text(), "Voy a leer");
        let calls = turn.tool_calls();
        assert_eq!(calls[0].1, "read_file");
        assert_eq!(calls[0].2, json!({"path":"src/a.rs"}));
        let raw = turn
            .parts
            .iter()
            .find_map(|p| match p {
                Part::Opaque { value, .. } => value.as_array().cloned(),
                _ => None,
            })
            .unwrap();
        assert_eq!(raw[0], json!({"type":"thinking","thinking":"hmm","signature":"sig"}));
        assert_eq!(raw[2]["input"], json!({"path":"src/a.rs"}));
    }

    #[test]
    fn invalid_tool_input_is_marked_and_replayable() {
        let (turn, _) = feed(&[
            json!({"type":"content_block_start","index":0,"content_block":{"type":"tool_use","id":"t","name":"x","input":{}}}),
            json!({"type":"content_block_delta","index":0,"delta":{"type":"input_json_delta","partial_json":"{\"a\":"}}),
            json!({"type":"content_block_stop","index":0}),
            json!({"type":"message_delta","delta":{"stop_reason":"max_tokens"}}),
        ]);
        assert_eq!(turn.tool_calls()[0].2, Value::Null);
        assert_eq!(turn.stop, StopReason::MaxTokens);
        let raw = turn.parts.iter().find_map(|p| match p {
            Part::Opaque { value, .. } => Some(value.clone()),
            _ => None,
        });
        assert_eq!(raw.unwrap()[0]["input"], json!({}));
    }

    #[test]
    fn stream_errors_map_to_provider_errors() {
        let mut acc = StreamAccumulator::default();
        let e = acc
            .apply(&json!({"type":"error","error":{"type":"overloaded_error"}}), &|_| {})
            .unwrap_err();
        assert_eq!(e, ProviderError::Overloaded);
    }

    #[test]
    fn body_replays_opaque_blocks_and_adds_tools() {
        let raw = json!([{"type":"thinking","thinking":"","signature":"s"},{"type":"tool_use","id":"t1","name":"read_file","input":{"path":"a"}}]);
        let mut req = LlmRequest::new("sys", vec![
            Message::user("hola"),
            Message {
                role: Role::Assistant,
                parts: vec![
                    Part::ToolCall { id: "t1".into(), name: "read_file".into(), input: json!({"path":"a"}) },
                    Part::Opaque { provider: ProviderId::Anthropic, value: raw.clone() },
                ],
            },
            Message {
                role: Role::User,
                parts: vec![Part::ToolResult { call_id: "t1".into(), name: "read_file".into(), content: "x".into(), is_error: false }],
            },
        ]);
        req.tools = vec![ToolSpec { name: "read_file".into(), description: "d".into(), schema: json!({"type":"object"}) }];
        req.web_search = true;
        req.effort = Effort::High;
        let body = build_body("claude-opus-5-5", &req);
        assert_eq!(body["messages"][1]["content"], raw);
        assert_eq!(body["messages"][2]["content"][0]["tool_use_id"], "t1");
        assert_eq!(body["tools"][0]["eager_input_streaming"], true);
        assert_eq!(body["tools"][1]["type"], "web_search_20260209");
        assert_eq!(body["output_config"]["effort"], "high");
        assert_eq!(body["fallbacks"], "default");
        assert!(body.get("temperature").is_none());
    }

    #[test]
    fn haiku_gets_basic_search_and_no_effort() {
        let mut req = LlmRequest::new("s", vec![Message::user("x")]);
        req.web_search = true;
        let body = build_body("claude-haiku-4-5", &req);
        assert_eq!(body["tools"][0]["type"], "web_search_20250305");
        assert!(body.get("output_config").is_none());
        assert!(body.get("fallbacks").is_none());
    }
}
