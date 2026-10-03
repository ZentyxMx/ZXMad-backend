//! Embedding providers. Text sent here leaves the machine, so semantic indexing is opt-in
//! (Settings › MAD › Knowledge). Lexical search works without any provider.

use std::sync::Arc;

use futures_util::future::BoxFuture;
use serde_json::{Value, json};
use tokio_util::sync::CancellationToken;

use crate::llm::ProviderError;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum EmbedKind {
    Query,
    Passage,
}

pub trait Embedder: Send + Sync {
    /// Stable id stored in the index, e.g. `nvidia:nvidia/llama-nemotron-embed-1b-v2`.
    fn model_key(&self) -> String;
    fn batch_size(&self) -> usize;
    fn embed<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        texts: &'a [String],
        kind: EmbedKind,
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<Vec<Vec<f32>>, ProviderError>>;
}

#[derive(Clone)]
pub struct EmbedConfig {
    pub embedder: Arc<dyn Embedder>,
    pub http: reqwest::Client,
    pub key: String,
}

/// NVIDIA API catalog embeddings (OpenAI-compatible `/v1/embeddings` with `input_type`).
/// Verified 2026-10-03: `nvidia/nemotron-3-embed-1b`, 2048 dims, multilingual (Spanish
/// included), 4096 tokens per input; the hosted API takes no `dimensions` field.
pub struct NvidiaEmbedder {
    pub model: String,
    /// Matryoshka truncation done locally (keep the first N values, renormalize).
    pub keep_dims: Option<usize>,
}

pub const NVIDIA_EMBED_URL: &str = "https://integrate.api.nvidia.com/v1/embeddings";
pub const NVIDIA_EMBED_MODEL: &str = "nvidia/nemotron-3-embed-1b";
pub const NVIDIA_RERANK_MODEL: &str = "nvidia/llama-nemotron-rerank-vl-1b-v2";
pub const NVIDIA_RERANK_URL: &str =
    "https://ai.api.nvidia.com/v1/retrieval/nvidia/llama-nemotron-rerank-vl-1b-v2/reranking";

impl NvidiaEmbedder {
    pub fn default_model() -> Self {
        Self { model: NVIDIA_EMBED_MODEL.into(), keep_dims: Some(1024) }
    }

    pub fn body(&self, texts: &[String], kind: EmbedKind) -> Value {
        json!({
            "model": self.model,
            "input": texts,
            "input_type": match kind { EmbedKind::Query => "query", EmbedKind::Passage => "passage" },
            "encoding_format": "float",
            "truncate": "END",
        })
    }
}

/// Parses an OpenAI-style embeddings response, ordered by `index`.
pub fn parse_embeddings(v: &Value, expected: usize) -> Result<Vec<Vec<f32>>, ProviderError> {
    let data = v
        .get("data")
        .and_then(Value::as_array)
        .ok_or_else(|| ProviderError::BadResponse("embeddings: missing data".into()))?;
    let mut rows: Vec<(usize, Vec<f32>)> = Vec::with_capacity(data.len());
    for (i, item) in data.iter().enumerate() {
        let index = item
            .get("index")
            .and_then(Value::as_u64)
            .and_then(|n| usize::try_from(n).ok())
            .unwrap_or(i);
        let vec: Vec<f32> = item
            .get("embedding")
            .and_then(Value::as_array)
            .ok_or_else(|| ProviderError::BadResponse("embeddings: missing vector".into()))?
            .iter()
            .map(|x| x.as_f64().map(|f| f as f32))
            .collect::<Option<Vec<f32>>>()
            .ok_or_else(|| ProviderError::BadResponse("embeddings: non-numeric value".into()))?;
        rows.push((index, vec));
    }
    rows.sort_by_key(|r| r.0);
    if rows.len() != expected {
        return Err(ProviderError::BadResponse("embeddings: wrong number of vectors".into()));
    }
    Ok(rows.into_iter().map(|r| r.1).collect())
}

impl Embedder for NvidiaEmbedder {
    fn model_key(&self) -> String {
        match self.keep_dims {
            Some(d) => format!("nvidia:{}@{d}", self.model),
            None => format!("nvidia:{}", self.model),
        }
    }

    fn batch_size(&self) -> usize {
        32
    }

    fn embed<'a>(
        &'a self,
        http: &'a reqwest::Client,
        key: &'a str,
        texts: &'a [String],
        kind: EmbedKind,
        cancel: &'a CancellationToken,
    ) -> BoxFuture<'a, Result<Vec<Vec<f32>>, ProviderError>> {
        Box::pin(async move {
            let request = http.post(NVIDIA_EMBED_URL).bearer_auth(key).json(&self.body(texts, kind));
            let value = crate::llm::http_json(request, cancel).await?;
            let mut rows = parse_embeddings(&value, texts.len())?;
            if let Some(d) = self.keep_dims {
                for row in rows.iter_mut() {
                    row.truncate(d);
                }
            }
            Ok(rows)
        })
    }
}

#[cfg(test)]
pub mod testing {
    //! Deterministic embedder for tests: bag of hashed tokens.
    use super::*;
    use crate::mad::rag::text::tokenize;

    pub struct HashEmbedder;

    pub fn hash_vector(text: &str) -> Vec<f32> {
        let mut v = vec![0.0f32; 64];
        for t in tokenize(text) {
            let h = t.bytes().fold(0xcbf29ce484222325u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x100000001b3));
            v[(h % 64) as usize] += 1.0;
        }
        v
    }

    impl Embedder for HashEmbedder {
        fn model_key(&self) -> String {
            "test:hash".into()
        }
        fn batch_size(&self) -> usize {
            4
        }
        fn embed<'a>(
            &'a self,
            _http: &'a reqwest::Client,
            _key: &'a str,
            texts: &'a [String],
            _kind: EmbedKind,
            _cancel: &'a CancellationToken,
        ) -> BoxFuture<'a, Result<Vec<Vec<f32>>, ProviderError>> {
            Box::pin(async move { Ok(texts.iter().map(|t| hash_vector(t)).collect()) })
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nvidia_body_and_parse() {
        let e = NvidiaEmbedder::default_model();
        let body = e.body(&["hola".into()], EmbedKind::Query);
        assert_eq!(body["input_type"], "query");
        assert_eq!(body["truncate"], "END");
        assert!(body.get("dimensions").is_none());
        assert_eq!(e.model_key(), "nvidia:nvidia/nemotron-3-embed-1b@1024");
        let resp = json!({"data":[{"index":1,"embedding":[0.0,1.0]},{"index":0,"embedding":[1.0,0.0]}]});
        let rows = parse_embeddings(&resp, 2).unwrap();
        assert_eq!(rows[0], vec![1.0, 0.0]);
        assert!(parse_embeddings(&resp, 3).is_err());
        assert!(parse_embeddings(&json!({"data":[{"embedding":["x"]}]}), 1).is_err());
    }
}
