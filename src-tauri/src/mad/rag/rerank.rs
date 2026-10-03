//! Optional reranking of fused hits with a cross-encoder (NVIDIA retrieval API).

use std::sync::Arc;

use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use crate::llm::ProviderError;

pub trait Reranker: Send + Sync {
    /// Returns (passage index, score) best first.
    fn rerank<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        query: &'a str,
        passages: &'a [String],
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<Vec<(usize, f32)>, ProviderError>>;
}

#[derive(Clone)]
pub struct RerankConfig {
    pub reranker: Arc<dyn Reranker>,
    pub http: reqwest::Client,
    pub key: String,
}

pub struct NvidiaReranker {
    pub model: String,
    pub url: String,
}

pub fn body(model: &str, query: &str, passages: &[String]) -> Value {
    json!({
        "model": model,
        "query": { "text": query },
        "passages": passages.iter().map(|p| json!({ "text": p })).collect::<Vec<_>>(),
        "truncate": "END",
    })
}

pub fn parse(v: &Value, count: usize) -> Result<Vec<(usize, f32)>, ProviderError> {
    let rankings = v
        .get("rankings")
        .and_then(Value::as_array)
        .ok_or_else(|| ProviderError::BadResponse("rerank: missing rankings".into()))?;
    let mut out: Vec<(usize, f32)> = rankings
        .iter()
        .filter_map(|r| {
            let idx = r.get("index").and_then(Value::as_u64).and_then(|i| usize::try_from(i).ok())?;
            let score = r.get("logit").or_else(|| r.get("score")).and_then(Value::as_f64)? as f32;
            (idx < count).then_some((idx, score))
        })
        .collect();
    out.sort_by(|a, b| b.1.total_cmp(&a.1));
    Ok(out)
}

impl Reranker for NvidiaReranker {
    fn rerank<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        query: &'a str,
        passages: &'a [String],
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<Vec<(usize, f32)>, ProviderError>> {
        Box::pin(async move {
            let request = http.post(&self.url).bearer_auth(key).json(&body(&self.model, query, passages));
            let value = crate::llm::http_json(request, cancel).await?;
            parse(&value, passages.len())
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn body_and_parse() {
        let b = body("m", "q", &["a".into(), "b".into()]);
        assert_eq!(b["passages"][1]["text"], "b");
        let v = json!({"rankings":[{"index":1,"logit":-2.0},{"index":0,"logit":3.5},{"index":9,"logit":9.0}]});
        assert_eq!(parse(&v, 2).unwrap(), vec![(0, 3.5), (1, -2.0)]);
        assert!(parse(&json!({}), 2).is_err());
    }
}
