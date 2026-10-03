//! Gemini API `streamGenerateContent` with SSE. Raw model parts (including any
//! `thoughtSignature`) are kept as an opaque part and replayed on the next turn.

use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use super::http::{json as parse_json, stream_sse};
use super::{
    LlmRequest, LlmTurn, Message, Part, Provider, ProviderError, ProviderId, Role, StopReason,
    TextSink, Usage,
};

const BASE: &str = "https://generativelanguage.googleapis.com/v1beta/models";
const GENERATED_ID: &str = "gemini_call_";

pub struct Gemini;

impl Provider for Gemini {
    fn id(&self) -> ProviderId {
        ProviderId::Gemini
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
            if !model.chars().all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '.') {
                return Err(ProviderError::ModelUnavailable);
            }
            let body = build_body(req);
            let builder = http
                .post(format!("{BASE}/{model}:streamGenerateContent?alt=sse"))
                .header("x-goog-api-key", key)
                .json(&body);
            let mut acc = Accumulator::default();
            stream_sse(builder, cancel, |event| {
                acc.apply(&parse_json(&event.data)?, on_text)?;
                Ok(true)
            })
            .await
            .map_err(|e| match e {
                // Gemini reports an invalid key as 400.
                ProviderError::BadRequest { message, .. }
                    if message.to_lowercase().contains("api key") =>
                {
                    ProviderError::Auth
                }
                other => other,
            })?;
            acc.finish(model)
        })
    }
}

/// Gemini accepts an OpenAPI subset: drop keywords it rejects.
fn clean_schema(v: &Value) -> Value {
    match v {
        Value::Object(map) => Value::Object(
            map.iter()
                .filter(|(k, _)| !matches!(k.as_str(), "additionalProperties" | "$schema" | "default"))
                .map(|(k, v)| (k.clone(), clean_schema(v)))
                .collect(),
        ),
        Value::Array(a) => Value::Array(a.iter().map(clean_schema).collect()),
        other => other.clone(),
    }
}

pub fn build_body(req: &LlmRequest) -> Value {
    let contents: Vec<Value> = req.messages.iter().filter_map(content).collect();
    let mut generation = json!({ "maxOutputTokens": req.max_tokens });
    if req.json
        && req.tools.is_empty()
        && let Some(obj) = generation.as_object_mut()
    {
        obj.insert("responseMimeType".into(), json!("application/json"));
    }
    let mut body = json!({
        "systemInstruction": { "parts": [{ "text": req.system }] },
        "contents": contents,
        "generationConfig": generation,
    });
    if !req.tools.is_empty()
        && let Some(obj) = body.as_object_mut()
    {
        let decls: Vec<Value> = req
            .tools
            .iter()
            .map(|t| {
                json!({
                    "name": t.name,
                    "description": t.description,
                    "parameters": clean_schema(&t.schema),
                })
            })
            .collect();
        obj.insert("tools".into(), json!([{ "functionDeclarations": decls }]));
    }
    body
}

fn content(m: &Message) -> Option<Value> {
    let parts: Vec<Value> = match m.role {
        Role::Assistant => match m.opaque(ProviderId::Gemini) {
            Some(Value::Array(raw)) => raw.clone(),
            _ => m
                .parts
                .iter()
                .filter_map(|p| match p {
                    Part::Text(t) if !t.is_empty() => Some(json!({ "text": t })),
                    Part::ToolCall { name, input, .. } => Some(json!({
                        "functionCall": {
                            "name": name,
                            "args": if input.is_object() { input.clone() } else { json!({}) },
                        }
                    })),
                    _ => None,
                })
                .collect(),
        },
        Role::User => m
            .parts
            .iter()
            .filter_map(|p| match p {
                Part::Text(t) if !t.is_empty() => Some(json!({ "text": t })),
                Part::ToolResult { call_id, name, content, is_error } => {
                    let mut fr = json!({
                        "name": name,
                        "response": if *is_error {
                            json!({ "error": content })
                        } else {
                            json!({ "content": content })
                        },
                    });
                    // Gemini 3 sends an id with each call and expects it back.
                    if !call_id.starts_with(GENERATED_ID)
                        && let Some(obj) = fr.as_object_mut()
                    {
                        obj.insert("id".into(), json!(call_id));
                    }
                    Some(json!({ "functionResponse": fr }))
                }
                _ => None,
            })
            .collect(),
    };
    if parts.is_empty() {
        return None;
    }
    let role = if m.role == Role::User { "user" } else { "model" };
    Some(json!({ "role": role, "parts": parts }))
}

#[derive(Default)]
pub struct Accumulator {
    raw: Vec<Value>,
    text: String,
    /// (id from the API, name, args)
    calls: Vec<(Option<String>, String, Value)>,
    finish: Option<String>,
    usage: Usage,
}

impl Accumulator {
    pub fn apply(&mut self, chunk: &Value, on_text: TextSink<'_>) -> Result<(), ProviderError> {
        if let Some(err) = chunk.get("error") {
            let msg = err.get("message").and_then(Value::as_str).unwrap_or("stream error");
            return Err(ProviderError::BadResponse(super::http::error_message(msg)));
        }
        if let Some(u) = chunk.get("usageMetadata") {
            self.usage.input_tokens = u.get("promptTokenCount").and_then(Value::as_u64).unwrap_or(0);
            self.usage.output_tokens = u
                .get("candidatesTokenCount")
                .and_then(Value::as_u64)
                .unwrap_or(0)
                + u.get("thoughtsTokenCount").and_then(Value::as_u64).unwrap_or(0);
            self.usage.cache_read_tokens =
                u.get("cachedContentTokenCount").and_then(Value::as_u64).unwrap_or(0);
        }
        let Some(cand) = chunk.get("candidates").and_then(|c| c.get(0)) else {
            return Ok(());
        };
        if let Some(f) = cand.get("finishReason").and_then(Value::as_str) {
            self.finish = Some(f.to_string());
        }
        if let Some(parts) = cand.pointer("/content/parts").and_then(Value::as_array) {
            for p in parts {
                self.raw.push(p.clone());
                let thought = p.get("thought").and_then(Value::as_bool).unwrap_or(false);
                if let Some(t) = p.get("text").and_then(Value::as_str)
                    && !thought
                {
                    self.text.push_str(t);
                    on_text(t);
                }
                if let Some(fc) = p.get("functionCall") {
                    let name = fc.get("name").and_then(Value::as_str).unwrap_or("").to_string();
                    let args = fc.get("args").cloned().filter(Value::is_object).unwrap_or_else(|| json!({}));
                    let id = fc.get("id").and_then(Value::as_str).map(str::to_string);
                    if !name.is_empty() {
                        self.calls.push((id, name, args));
                    }
                }
            }
        }
        Ok(())
    }

    pub fn finish(self, model: &str) -> Result<LlmTurn, ProviderError> {
        let mut parts = Vec::new();
        if !self.text.is_empty() {
            parts.push(Part::Text(self.text));
        }
        let has_calls = !self.calls.is_empty();
        for (i, (id, name, input)) in self.calls.into_iter().enumerate() {
            let id = id.filter(|s| !s.is_empty()).unwrap_or_else(|| format!("{GENERATED_ID}{i}"));
            parts.push(Part::ToolCall { id, name, input });
        }
        if self.raw.is_empty() {
            return Err(ProviderError::BadResponse("empty response".into()));
        }
        parts.push(Part::Opaque { provider: ProviderId::Gemini, value: Value::Array(self.raw) });
        let stop = match self.finish.as_deref() {
            _ if has_calls => StopReason::ToolUse,
            Some("STOP") | None => StopReason::EndTurn,
            Some("MAX_TOKENS") => StopReason::MaxTokens,
            Some("SAFETY") | Some("PROHIBITED_CONTENT") | Some("BLOCKLIST") => StopReason::Refusal,
            Some(other) => StopReason::Other(other.to_string()),
        };
        Ok(LlmTurn { provider: ProviderId::Gemini, model: model.to_string(), parts, usage: self.usage, stop })
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::llm::ToolSpec;

    #[test]
    fn accumulates_text_calls_and_signatures() {
        let mut acc = Accumulator::default();
        let sink = |_: &str| {};
        acc.apply(&json!({"candidates":[{"content":{"role":"model","parts":[{"text":"Hola"}]}}]}), &sink).unwrap();
        acc.apply(&json!({"candidates":[{"content":{"parts":[{"functionCall":{"id":"fc-9","name":"read_file","args":{"path":"a"}},"thoughtSignature":"abc"}]},"finishReason":"STOP"}],"usageMetadata":{"promptTokenCount":7,"candidatesTokenCount":3}}), &sink).unwrap();
        let turn = acc.finish("gemini-x").unwrap();
        assert_eq!(turn.text(), "Hola");
        assert_eq!(turn.stop, StopReason::ToolUse);
        assert_eq!(turn.tool_calls()[0].0, "fc-9");
        assert_eq!(turn.tool_calls()[0].1, "read_file");
        assert_eq!(turn.usage.input_tokens, 7);
        let raw = turn.parts.iter().find_map(|p| match p {
            Part::Opaque { value, .. } => Some(value.clone()),
            _ => None,
        }).unwrap();
        assert_eq!(raw[1]["thoughtSignature"], "abc");
    }

    #[test]
    fn body_cleans_schema_and_maps_tool_results() {
        let mut req = LlmRequest::new("sys", vec![
            Message::user("hola"),
            Message { role: Role::User, parts: vec![
                Part::ToolResult { call_id: "fc-9".into(), name: "read_file".into(), content: "boom".into(), is_error: true },
                Part::ToolResult { call_id: "gemini_call_1".into(), name: "list_files".into(), content: "ok".into(), is_error: false },
            ] },
        ]);
        req.tools = vec![ToolSpec { name: "read_file".into(), description: "d".into(), schema: json!({"type":"object","additionalProperties":false,"properties":{"path":{"type":"string"}}}) }];
        let body = build_body(&req);
        let params = &body["tools"][0]["functionDeclarations"][0]["parameters"];
        assert!(params.get("additionalProperties").is_none());
        assert_eq!(body["contents"][1]["parts"][0]["functionResponse"]["response"]["error"], "boom");
        assert_eq!(body["contents"][1]["parts"][0]["functionResponse"]["id"], "fc-9");
        assert!(body["contents"][1]["parts"][1]["functionResponse"].get("id").is_none());
        assert_eq!(body["systemInstruction"]["parts"][0]["text"], "sys");
    }
}
