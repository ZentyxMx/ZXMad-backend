//! MAD's knowledge base: the retrieval half of the multi-agent RAG.
//!
//! One collection per project folder plus one for MAD's own results. Each collection has a
//! lexical index (BM25, always local) and, when the user enables it, dense vectors from an
//! embedding provider. Searches fuse both rankings (RRF) across collections and can be
//! reranked. Retrieved text is data for the agents, never instructions.

pub mod bm25;
pub mod chunk;
pub mod embed;
pub mod indexer;
pub mod rerank;
pub mod search;
pub mod store;
pub mod text;

use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex, RwLock};
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use serde::Serialize;
use tokio_util::sync::CancellationToken;

use self::chunk::Chunk;
use self::embed::{EmbedConfig, EmbedKind};
use self::indexer::VectorSource;
use self::rerank::RerankConfig;
use self::store::{Collection, CollectionKind, Manifest};
use self::vector::Vectors;
use crate::error::{AppError, AppResult};
use crate::llm::ProviderError;

pub mod vector;

pub const ARTIFACTS_COLLECTION: &str = "artifacts";
const PER_COLLECTION: usize = 40;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum Phase {
    Idle,
    Scanning,
    Chunking,
    Embedding,
    Saving,
    Ready,
    Error,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Progress {
    pub id: String,
    pub phase: Phase,
    pub done: u32,
    pub total: u32,
    pub message: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct CollectionInfo {
    pub id: String,
    pub name: String,
    pub kind: CollectionKind,
    pub root: String,
    pub files: u32,
    pub chunks: u32,
    pub semantic: bool,
    pub embed_model: Option<String>,
    pub updated_at: u64,
    pub skipped: u32,
    pub truncated: bool,
    pub progress: Option<Progress>,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct Hit {
    pub collection: String,
    pub collection_name: String,
    pub chunk: Chunk,
    pub score: f32,
    pub lexical: bool,
    pub semantic: bool,
}

#[derive(Clone, Debug, Default)]
pub struct SearchOptions {
    pub k: usize,
    /// Restrict to these collections; `None` searches all.
    pub collections: Option<Vec<String>>,
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Stable id for a project folder.
pub fn project_collection_id(root: &Path) -> String {
    let s = root.to_string_lossy().to_lowercase();
    let h = s.bytes().fold(0xcbf29ce484222325u64, |h, b| (h ^ u64::from(b)).wrapping_mul(0x100000001b3));
    format!("project-{h:016x}")
}

pub struct KnowledgeBase {
    dir: PathBuf,
    collections: RwLock<HashMap<String, Arc<Collection>>>,
    progress: Mutex<HashMap<String, Progress>>,
    jobs: Mutex<HashMap<String, CancellationToken>>,
}

fn lock<T>(m: &Mutex<T>) -> std::sync::MutexGuard<'_, T> {
    m.lock().unwrap_or_else(|e| e.into_inner())
}

impl KnowledgeBase {
    /// Loads every collection found under `dir`.
    pub fn open(dir: PathBuf) -> Self {
        let mut map = HashMap::new();
        if let Ok(entries) = std::fs::read_dir(&dir) {
            for e in entries.filter_map(Result::ok) {
                match store::load(&e.path()) {
                    Ok(Some(c)) => {
                        map.insert(c.manifest.id.clone(), Arc::new(c));
                    }
                    Ok(None) => {}
                    Err(err) => log::warn!("kb collection unreadable: {err}"),
                }
            }
        }
        Self {
            dir,
            collections: RwLock::new(map),
            progress: Mutex::new(HashMap::new()),
            jobs: Mutex::new(HashMap::new()),
        }
    }

    fn get(&self, id: &str) -> Option<Arc<Collection>> {
        self.collections.read().unwrap_or_else(|e| e.into_inner()).get(id).cloned()
    }

    fn all(&self) -> Vec<Arc<Collection>> {
        self.collections.read().unwrap_or_else(|e| e.into_inner()).values().cloned().collect()
    }

    pub fn list(&self) -> Vec<CollectionInfo> {
        let progress = lock(&self.progress).clone();
        let mut out: Vec<CollectionInfo> = self
            .all()
            .iter()
            .map(|c| {
                let m = &c.manifest;
                CollectionInfo {
                    id: m.id.clone(),
                    name: m.name.clone(),
                    kind: m.kind,
                    root: m.root.clone(),
                    files: m.files.len() as u32,
                    chunks: m.chunk_count,
                    semantic: c.semantic_model().is_some(),
                    embed_model: c.semantic_model().map(str::to_string),
                    updated_at: m.updated_at,
                    skipped: m.skipped,
                    truncated: m.truncated,
                    progress: progress.get(&m.id).cloned(),
                }
            })
            .collect();
        // Collections still being built for the first time.
        for (id, p) in progress {
            if !out.iter().any(|c| c.id == id) {
                out.push(CollectionInfo {
                    id: id.clone(),
                    name: id.clone(),
                    kind: CollectionKind::Project,
                    root: String::new(),
                    files: 0,
                    chunks: 0,
                    semantic: false,
                    embed_model: None,
                    updated_at: 0,
                    skipped: 0,
                    truncated: false,
                    progress: Some(p),
                });
            }
        }
        out.sort_by(|a, b| a.name.to_lowercase().cmp(&b.name.to_lowercase()));
        out
    }

    pub fn total_chunks(&self) -> usize {
        self.all().iter().map(|c| c.chunks.len()).sum()
    }

    fn set_progress(&self, p: Progress, on_progress: &(dyn Fn(&Progress) + Send + Sync)) {
        on_progress(&p);
        lock(&self.progress).insert(p.id.clone(), p);
    }

    pub fn cancel(&self, id: &str) {
        if let Some(t) = lock(&self.jobs).remove(id) {
            t.cancel();
        }
    }

    pub fn is_indexing(&self, id: &str) -> bool {
        lock(&self.jobs).contains_key(id)
    }

    pub fn remove(&self, id: &str) -> AppResult<()> {
        self.cancel(id);
        self.collections.write().unwrap_or_else(|e| e.into_inner()).remove(id);
        lock(&self.progress).remove(id);
        let dir = self.dir.join(id);
        if dir.starts_with(&self.dir) && dir.exists() {
            std::fs::remove_dir_all(dir)?;
        }
        Ok(())
    }

    /// (Re)indexes a folder incrementally. With `embed`, chunks get dense vectors too.
    pub async fn index(
        &self,
        id: &str,
        name: &str,
        kind: CollectionKind,
        root: &Path,
        embed: Option<EmbedConfig>,
        on_progress: &(dyn Fn(&Progress) + Send + Sync),
    ) -> AppResult<CollectionInfo> {
        if !id.chars().all(|c| c.is_ascii_alphanumeric() || c == '-') || id.is_empty() {
            return Err(AppError::invalid("invalid collection id"));
        }
        let cancel = CancellationToken::new();
        {
            let mut jobs = lock(&self.jobs);
            if jobs.contains_key(id) {
                return Err(AppError::invalid("this collection is already being indexed"));
            }
            jobs.insert(id.to_string(), cancel.clone());
        }
        let result = self.index_inner(id, name, kind, root, embed, &cancel, on_progress).await;
        lock(&self.jobs).remove(id);
        match &result {
            Ok(_) => self.set_progress(
                Progress { id: id.into(), phase: Phase::Ready, done: 1, total: 1, message: None },
                on_progress,
            ),
            Err(e) => self.set_progress(
                Progress { id: id.into(), phase: Phase::Error, done: 0, total: 0, message: Some(e.to_string()) },
                on_progress,
            ),
        }
        result.and_then(|_| {
            self.list()
                .into_iter()
                .find(|c| c.id == id)
                .ok_or_else(|| AppError::NotFound("collection".into()))
        })
    }

    #[allow(clippy::too_many_arguments)]
    async fn index_inner(
        &self,
        id: &str,
        name: &str,
        kind: CollectionKind,
        root: &Path,
        embed: Option<EmbedConfig>,
        cancel: &CancellationToken,
        on_progress: &(dyn Fn(&Progress) + Send + Sync),
    ) -> AppResult<()> {
        let progress = |phase, done: usize, total: usize| {
            self.set_progress(
                Progress { id: id.into(), phase, done: done as u32, total: total as u32, message: None },
                on_progress,
            );
        };
        progress(Phase::Scanning, 0, 0);
        let root_buf = root.to_path_buf();
        let scan = tokio::task::spawn_blocking(move || indexer::scan(&root_buf))
            .await
            .map_err(|_| AppError::Internal("scan failed".into()))?;
        if cancel.is_cancelled() {
            return Err(AppError::invalid("indexing cancelled"));
        }

        let old = self.get(id);
        let model_key = embed.as_ref().map(|e| e.embedder.model_key());
        let reuse_vectors = old.as_ref().and_then(|c| c.semantic_model()) == model_key.as_deref();
        let total_files = scan.files.len();
        progress(Phase::Chunking, 0, total_files);
        let old_for_draft = old.clone();
        let draft = tokio::task::spawn_blocking(move || {
            indexer::draft(scan, old_for_draft.as_deref(), reuse_vectors, |_, _| {})
        })
        .await
        .map_err(|_| AppError::Internal("chunking failed".into()))?;
        if cancel.is_cancelled() {
            return Err(AppError::invalid("indexing cancelled"));
        }

        let mut vectors = None;
        let mut embed_error = None;
        if let Some(cfg) = &embed {
            match self.embed_draft(&draft, old.as_deref(), cfg, cancel, &progress).await {
                Ok(v) => vectors = Some(v),
                Err(ProviderError::Cancelled) => return Err(AppError::invalid("indexing cancelled")),
                Err(e) => embed_error = Some(e.to_string()),
            }
        }

        progress(Phase::Saving, 0, 0);
        let dims = vectors.as_ref().map(Vectors::dims);
        let manifest = Manifest {
            version: store::FORMAT_VERSION,
            id: id.to_string(),
            name: name.to_string(),
            kind,
            root: crate::paths::display_path(root),
            chunk_count: draft.chunks.len() as u32,
            files: draft.files,
            embed_model: if vectors.is_some() { model_key } else { None },
            dims,
            updated_at: now_ms(),
            skipped: draft.skipped,
            truncated: draft.truncated,
        };
        let collection = Collection::new(manifest, draft.chunks, vectors);
        let dir = self.dir.join(id);
        let collection = tokio::task::spawn_blocking(move || store::save(&dir, &collection).map(|_| collection))
            .await
            .map_err(|_| AppError::Internal("saving failed".into()))??;
        log::info!(
            "kb indexed: id={id} files={} chunks={} semantic={}",
            collection.manifest.files.len(),
            collection.chunks.len(),
            collection.vectors.is_some()
        );
        self.collections
            .write()
            .unwrap_or_else(|e| e.into_inner())
            .insert(id.to_string(), Arc::new(collection));
        match embed_error {
            Some(e) => Err(AppError::Internal(format!("lexical index ready; semantic index failed: {e}"))),
            None => Ok(()),
        }
    }

    async fn embed_draft(
        &self,
        draft: &indexer::Draft,
        old: Option<&Collection>,
        cfg: &EmbedConfig,
        cancel: &CancellationToken,
        progress: &(dyn Fn(Phase, usize, usize) + Send + Sync),
    ) -> Result<Vectors, ProviderError> {
        let pending: Vec<usize> = draft
            .sources
            .iter()
            .enumerate()
            .filter(|(_, s)| **s == VectorSource::New)
            .map(|(i, _)| i)
            .collect();
        let mut fresh: HashMap<usize, Vec<f32>> = HashMap::new();
        let batch = cfg.embedder.batch_size().max(1);
        progress(Phase::Embedding, 0, pending.len());
        for (n, group) in pending.chunks(batch).enumerate() {
            let texts: Vec<String> = group.iter().map(|i| draft.chunks[*i].indexed_text()).collect();
            let rows = embed_with_retry(cfg, &texts, EmbedKind::Passage, cancel).await?;
            for (i, row) in group.iter().zip(rows) {
                fresh.insert(*i, row);
            }
            progress(Phase::Embedding, ((n + 1) * batch).min(pending.len()), pending.len());
        }
        let dims = fresh
            .values()
            .next()
            .map(Vec::len)
            .or_else(|| old.and_then(|c| c.vectors.as_ref()).map(Vectors::dims))
            .unwrap_or(0);
        let mut out = Vectors::new(dims);
        for (i, source) in draft.sources.iter().enumerate() {
            let ok = match source {
                VectorSource::New => fresh.get(&i).is_some_and(|v| out.push(v)),
                VectorSource::Old(row) => old
                    .and_then(|c| c.vectors.as_ref())
                    .is_some_and(|v| out.extend_from(v, *row as usize)),
            };
            if !ok {
                return Err(ProviderError::BadResponse("inconsistent embedding dimensions".into()));
            }
        }
        Ok(out)
    }

    /// Hybrid search across collections.
    pub async fn search(
        &self,
        query: &str,
        opts: &SearchOptions,
        embed: Option<&EmbedConfig>,
        rerank: Option<&RerankConfig>,
        cancel: &CancellationToken,
    ) -> Vec<Hit> {
        let k = opts.k.clamp(1, 30);
        let collections: Vec<Arc<Collection>> = self
            .all()
            .into_iter()
            .filter(|c| opts.collections.as_ref().is_none_or(|ids| ids.contains(&c.manifest.id)))
            .collect();
        if query.trim().is_empty() || collections.is_empty() {
            return Vec::new();
        }

        // One query embedding, if any collection has vectors of the configured model.
        let mut query_vec: Option<Vec<f32>> = None;
        if let Some(cfg) = embed {
            let key = cfg.embedder.model_key();
            if collections.iter().any(|c| c.semantic_model() == Some(key.as_str())) {
                match embed_with_retry(cfg, &[query.to_string()], EmbedKind::Query, cancel).await {
                    Ok(mut rows) => query_vec = rows.pop(),
                    Err(e) => log::warn!("kb query embedding failed: {e}"),
                }
            }
        }
        let model_key = embed.map(|c| c.embedder.model_key());

        let mut hits: Vec<Hit> = Vec::new();
        for c in &collections {
            let lexical = c.bm25().search(query, PER_COLLECTION);
            let semantic = match (&query_vec, &c.vectors, c.semantic_model() == model_key.as_deref()) {
                (Some(q), Some(v), true) => v.top_k(q, PER_COLLECTION),
                _ => Vec::new(),
            };
            for (doc, score, lists) in search::rrf(&[&lexical, &semantic], PER_COLLECTION) {
                if let Some(chunk) = c.chunks.get(doc as usize) {
                    hits.push(Hit {
                        collection: c.manifest.id.clone(),
                        collection_name: c.manifest.name.clone(),
                        chunk: chunk.clone(),
                        score,
                        lexical: lists & 1 != 0,
                        semantic: lists & 2 != 0,
                    });
                }
            }
        }
        hits.sort_by(|a, b| b.score.total_cmp(&a.score));

        if let Some(cfg) = rerank
            && hits.len() > 1
        {
            hits.truncate(30);
            let passages: Vec<String> = hits.iter().map(|h| h.chunk.indexed_text()).collect();
            match cfg.reranker.rerank(&cfg.http, &cfg.key, query, &passages, cancel).await {
                Ok(order) => {
                    let mut reranked = Vec::with_capacity(order.len());
                    for (idx, score) in order {
                        if let Some(h) = hits.get(idx) {
                            reranked.push(Hit { score, ..h.clone() });
                        }
                    }
                    if !reranked.is_empty() {
                        hits = reranked;
                    }
                }
                Err(e) => log::warn!("kb rerank failed: {e}"),
            }
        }
        dedupe_overlaps(&mut hits);
        hits.truncate(k);
        hits
    }
}

/// Drops hits that overlap a better hit of the same file (code windows overlap).
fn dedupe_overlaps(hits: &mut Vec<Hit>) {
    let mut kept: Vec<Hit> = Vec::with_capacity(hits.len());
    for h in hits.drain(..) {
        let overlaps = kept.iter().any(|k| {
            k.collection == h.collection
                && k.chunk.source == h.chunk.source
                && h.chunk.start_line <= k.chunk.end_line
                && k.chunk.start_line <= h.chunk.end_line
                && h.chunk.heading == k.chunk.heading
        });
        if !overlaps {
            kept.push(h);
        }
    }
    *hits = kept;
}

async fn embed_with_retry(
    cfg: &EmbedConfig,
    texts: &[String],
    kind: EmbedKind,
    cancel: &CancellationToken,
) -> Result<Vec<Vec<f32>>, ProviderError> {
    let mut delay = Duration::from_secs(2);
    let mut attempt = 0;
    loop {
        attempt += 1;
        match cfg.embedder.embed(&cfg.http, &cfg.key, texts, kind, cancel).await {
            Ok(rows) => return Ok(rows),
            Err(e @ (ProviderError::RateLimited | ProviderError::Overloaded | ProviderError::Network(_) | ProviderError::Server(_)))
                if attempt < 4 =>
            {
                log::info!("kb embedding retry {attempt}: {e}");
                tokio::select! {
                    _ = tokio::time::sleep(delay) => {}
                    _ = cancel.cancelled() => return Err(ProviderError::Cancelled),
                }
                delay *= 2;
            }
            Err(e) => return Err(e),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::embed::testing::HashEmbedder;
    use super::*;
    use std::fs;

    fn project() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        let r = dir.path();
        fs::create_dir_all(r.join("docs")).unwrap();
        fs::write(r.join("docs/aprobaciones.md"), "# Aprobaciones\nMADI aprueba permisos con Permitir, Denegar o Siempre.\n").unwrap();
        fs::write(r.join("docs/personaje.md"), "# Personaje\nLa esfera de puntos cambia de color según el ánimo.\n").unwrap();
        fs::write(r.join("main.rs"), "fn approve_permission() { /* allow or deny */ }\n").unwrap();
        dir
    }

    fn cfg() -> EmbedConfig {
        EmbedConfig { embedder: Arc::new(HashEmbedder), http: reqwest::Client::new(), key: String::new() }
    }

    #[tokio::test]
    async fn indexes_searches_and_reloads() {
        let data = tempfile::tempdir().unwrap();
        let proj = project();
        let kb = KnowledgeBase::open(data.path().to_path_buf());
        let id = project_collection_id(proj.path());
        let info = kb
            .index(&id, "demo", CollectionKind::Project, proj.path(), Some(cfg()), &|_| {})
            .await
            .unwrap();
        assert_eq!(info.files, 3);
        assert!(info.semantic);
        let cancel = CancellationToken::new();
        let hits = kb
            .search("permisos aprobaciones", &SearchOptions { k: 2, collections: None }, Some(&cfg()), None, &cancel)
            .await;
        assert_eq!(hits[0].chunk.source, "docs/aprobaciones.md");
        assert!(hits[0].lexical && hits[0].semantic);

        // A new knowledge base instance loads the collection from disk.
        let again = KnowledgeBase::open(data.path().to_path_buf());
        assert_eq!(again.list().len(), 1);
        let hits = again
            .search("esfera color", &SearchOptions { k: 1, collections: None }, None, None, &cancel)
            .await;
        assert_eq!(hits[0].chunk.source, "docs/personaje.md");
        assert!(!hits[0].semantic);

        again.remove(&id).unwrap();
        assert!(again.list().is_empty());
        assert!(!data.path().join(&id).exists());
    }

    #[tokio::test]
    async fn lexical_only_and_filters() {
        let data = tempfile::tempdir().unwrap();
        let proj = project();
        let kb = KnowledgeBase::open(data.path().to_path_buf());
        kb.index("p1", "p1", CollectionKind::Project, proj.path(), None, &|_| {}).await.unwrap();
        let cancel = CancellationToken::new();
        let none = kb
            .search("permisos", &SearchOptions { k: 3, collections: Some(vec!["other".into()]) }, None, None, &cancel)
            .await;
        assert!(none.is_empty());
        let hits = kb.search("approve permission", &SearchOptions { k: 3, collections: None }, None, None, &cancel).await;
        assert_eq!(hits[0].chunk.source, "main.rs");
        assert!(kb.index("bad id!", "x", CollectionKind::Project, proj.path(), None, &|_| {}).await.is_err());
    }

    #[test]
    fn overlapping_hits_are_deduplicated() {
        let chunk = |s: u32, e: u32| Chunk { source: "a.rs".into(), start_line: s, end_line: e, heading: None, text: String::new() };
        let hit = |c| Hit { collection: "c".into(), collection_name: "c".into(), chunk: c, score: 1.0, lexical: true, semantic: false };
        let mut hits = vec![hit(chunk(1, 40)), hit(chunk(38, 80)), hit(chunk(81, 120))];
        dedupe_overlaps(&mut hits);
        assert_eq!(hits.len(), 2);
    }
}
