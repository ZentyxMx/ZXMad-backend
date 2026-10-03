//! Shared HTTP plumbing for providers: send, map status codes, stream SSE with cancellation.

use futures_util::StreamExt;
use serde_json::Value;
use tokio_util::sync::CancellationToken;

use super::ProviderError;
use super::sse::{SseEvent, SseParser};
use crate::secrets::redact;

const MAX_ERROR_BODY: usize = 8 * 1024;

/// Extracts a short, redacted message from a provider error body.
pub fn error_message(body: &str) -> String {
    let parsed: Option<Value> = serde_json::from_str(body).ok();
    let msg = parsed
        .as_ref()
        .and_then(|v| {
            v.pointer("/error/message")
                .or_else(|| v.pointer("/message"))
                .or_else(|| v.pointer("/detail"))
                .or_else(|| v.pointer("/error"))
                .and_then(Value::as_str)
                .map(str::to_string)
        })
        .unwrap_or_else(|| body.to_string());
    let msg: String = msg.chars().take(300).collect();
    redact(msg.trim())
}

/// Maps an HTTP failure to a [`ProviderError`]. Bodies are inspected for credit exhaustion,
/// which some providers report as 400 or 429.
pub fn map_status(status: u16, body: &str) -> ProviderError {
    let lower = body.to_lowercase();
    let credits = lower.contains("credit balance")
        || lower.contains("insufficient_quota")
        || lower.contains("billing")
        || lower.contains("out of credits")
        || lower.contains("exceeded your current quota");
    match status {
        401 | 403 => ProviderError::Auth,
        402 => ProviderError::OutOfCredits,
        404 | 410 => ProviderError::ModelUnavailable,
        429 if credits => ProviderError::OutOfCredits,
        429 => ProviderError::RateLimited,
        503 | 529 => ProviderError::Overloaded,
        400 | 422 if credits => ProviderError::OutOfCredits,
        400..=499 => ProviderError::BadRequest { status, message: error_message(body) },
        _ => ProviderError::Server(status),
    }
}

/// Sends the request and streams SSE events to `on_event` until the stream ends, the
/// callback returns `Ok(false)` or the token is cancelled.
pub async fn stream_sse(
    request: reqwest::RequestBuilder,
    cancel: &CancellationToken,
    mut on_event: impl FnMut(SseEvent) -> Result<bool, ProviderError>,
) -> Result<(), ProviderError> {
    let response = tokio::select! {
        r = request.send() => r.map_err(|e| ProviderError::Network(network_message(&e)))?,
        _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
    };
    let status = response.status().as_u16();
    if !(200..300).contains(&status) {
        let body = read_limited(response, cancel).await?;
        return Err(map_status(status, &body));
    }
    if status == 202 {
        return Err(ProviderError::BadResponse("asynchronous responses are not supported".into()));
    }
    let mut parser = SseParser::new();
    let mut stream = response.bytes_stream();
    loop {
        let next = tokio::select! {
            n = stream.next() => n,
            _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
        };
        let Some(chunk) = next else { break };
        let chunk = chunk.map_err(|e| ProviderError::Network(network_message(&e)))?;
        for event in parser.feed(&chunk) {
            if !on_event(event)? {
                return Ok(());
            }
        }
    }
    for event in parser.finish() {
        if !on_event(event)? {
            return Ok(());
        }
    }
    Ok(())
}

/// Sends a request and parses a JSON response (non-streaming endpoints: embeddings, rerank,
/// media generation).
pub async fn http_json(
    request: reqwest::RequestBuilder,
    cancel: &CancellationToken,
) -> Result<Value, ProviderError> {
    let response = tokio::select! {
        r = request.send() => r.map_err(|e| ProviderError::Network(network_message(&e)))?,
        _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
    };
    let status = response.status().as_u16();
    if !(200..300).contains(&status) {
        let body = read_limited(response, cancel).await?;
        return Err(map_status(status, &body));
    }
    let bytes = tokio::select! {
        b = response.bytes() => b.map_err(|e| ProviderError::Network(network_message(&e)))?,
        _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
    };
    serde_json::from_slice(&bytes).map_err(|_| ProviderError::BadResponse("invalid JSON response".into()))
}

async fn read_limited(
    response: reqwest::Response,
    cancel: &CancellationToken,
) -> Result<String, ProviderError> {
    let mut stream = response.bytes_stream();
    let mut buf: Vec<u8> = Vec::new();
    loop {
        let next = tokio::select! {
            n = stream.next() => n,
            _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
        };
        match next {
            Some(Ok(chunk)) => {
                buf.extend_from_slice(&chunk);
                if buf.len() >= MAX_ERROR_BODY {
                    buf.truncate(MAX_ERROR_BODY);
                    break;
                }
            }
            Some(Err(_)) | None => break,
        }
    }
    Ok(String::from_utf8_lossy(&buf).into_owned())
}

/// reqwest errors can include the full URL; keep only the kind.
pub fn network_message(e: &reqwest::Error) -> String {
    if e.is_timeout() {
        "timeout".into()
    } else if e.is_connect() {
        "could not connect".into()
    } else if e.is_body() || e.is_decode() {
        "connection interrupted".into()
    } else {
        "request failed".into()
    }
}

/// Parses an SSE data payload as JSON.
pub fn json(data: &str) -> Result<Value, ProviderError> {
    serde_json::from_str(data).map_err(|_| ProviderError::BadResponse("invalid JSON in stream".into()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn maps_statuses() {
        assert_eq!(map_status(401, ""), ProviderError::Auth);
        assert_eq!(map_status(402, ""), ProviderError::OutOfCredits);
        assert_eq!(map_status(410, ""), ProviderError::ModelUnavailable);
        assert_eq!(map_status(429, "{}"), ProviderError::RateLimited);
        assert_eq!(
            map_status(429, r#"{"error":{"type":"insufficient_quota"}}"#),
            ProviderError::OutOfCredits
        );
        assert_eq!(
            map_status(400, r#"{"error":{"message":"Your credit balance is too low"}}"#),
            ProviderError::OutOfCredits
        );
        assert_eq!(map_status(529, ""), ProviderError::Overloaded);
        assert_eq!(map_status(500, ""), ProviderError::Server(500));
        assert_eq!(
            map_status(400, r#"{"error":{"message":"bad tool schema"}}"#),
            ProviderError::BadRequest { status: 400, message: "bad tool schema".into() }
        );
    }

    #[test]
    fn error_message_is_short_and_redacted() {
        let body = r#"{"error":{"message":"Incorrect API key provided: sk-proj-abcdefghijklmnop"}}"#;
        let m = error_message(body);
        assert!(m.contains("[redacted]"));
        assert!(!m.contains("abcdefghijklmnop"));
        assert!(error_message(&"x".repeat(1000)).chars().count() <= 300);
    }
}
