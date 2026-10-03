//! On-disk format of a knowledge collection:
//!
//! ```text
//! kb/<id>/manifest.json   files, counts, embedding model (written last)
//! kb/<id>/chunks.jsonl    one chunk per line
//! kb/<id>/vectors.f32     optional dense vectors, one row per chunk
//! ```
//! Every file is written atomically; a manifest that does not match its chunks is ignored.

use std::fs;
use std::io::{BufRead, BufReader};
use std::path::Path;
use std::sync::OnceLock;

use serde::{Deserialize, Serialize};

use super::bm25::Bm25;
use super::chunk::Chunk;
use super::vector::Vectors;
use crate::atomic::{read_json, write_atomic, write_json_atomic};
use crate::error::AppResult;

pub const FORMAT_VERSION: u32 = 1;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum CollectionKind {
    /// A project folder chosen by the user.
    Project,
    /// MAD's own results (documents and answers of finished goals).
    Artifacts,
}

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct FileEntry {
    pub path: String,
    pub size: u64,
    pub mtime: u64,
    pub first_chunk: u32,
    pub chunk_count: u32,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Manifest {
    pub version: u32,
    pub id: String,
    pub name: String,
    pub kind: CollectionKind,
    pub root: String,
    pub files: Vec<FileEntry>,
    pub chunk_count: u32,
    pub embed_model: Option<String>,
    pub dims: Option<usize>,
    pub updated_at: u64,
    /// Files left out (too large, binary, over the limit).
    pub skipped: u32,
    pub truncated: bool,
}

#[derive(Debug)]
pub struct Collection {
    pub manifest: Manifest,
    pub chunks: Vec<Chunk>,
    pub vectors: Option<Vectors>,
    bm25: OnceLock<Bm25>,
}

impl Collection {
    pub fn new(manifest: Manifest, chunks: Vec<Chunk>, vectors: Option<Vectors>) -> Self {
        let vectors = vectors.filter(|v| v.len() == chunks.len() && !chunks.is_empty());
        Self { manifest, chunks, vectors, bm25: OnceLock::new() }
    }

    /// Built lazily on first search.
    pub fn bm25(&self) -> &Bm25 {
        self.bm25.get_or_init(|| Bm25::build(self.chunks.iter().map(Chunk::indexed_text)))
    }

    pub fn semantic_model(&self) -> Option<&str> {
        self.vectors.as_ref().and(self.manifest.embed_model.as_deref())
    }
}

pub fn load(dir: &Path) -> AppResult<Option<Collection>> {
    let Some(manifest) = read_json::<Manifest>(&dir.join("manifest.json"))? else {
        return Ok(None);
    };
    if manifest.version != FORMAT_VERSION {
        return Ok(None);
    }
    let file = match fs::File::open(dir.join("chunks.jsonl")) {
        Ok(f) => f,
        Err(_) => return Ok(None),
    };
    let mut chunks = Vec::with_capacity(manifest.chunk_count as usize);
    for line in BufReader::new(file).lines() {
        let line = line?;
        if line.trim().is_empty() {
            continue;
        }
        chunks.push(serde_json::from_str::<Chunk>(&line)?);
    }
    if chunks.len() != manifest.chunk_count as usize {
        log::warn!("kb collection {} is inconsistent; ignoring it", manifest.id);
        return Ok(None);
    }
    let vectors = match fs::read(dir.join("vectors.f32")) {
        Ok(bytes) => Vectors::from_bytes(&bytes),
        Err(_) => None,
    };
    Ok(Some(Collection::new(manifest, chunks, vectors)))
}

pub fn save(dir: &Path, c: &Collection) -> AppResult<()> {
    fs::create_dir_all(dir)?;
    let mut jsonl = Vec::new();
    for chunk in &c.chunks {
        serde_json::to_writer(&mut jsonl, chunk)?;
        jsonl.push(b'\n');
    }
    write_atomic(&dir.join("chunks.jsonl"), &jsonl)?;
    match &c.vectors {
        Some(v) => write_atomic(&dir.join("vectors.f32"), &v.to_bytes())?,
        None => {
            let _ = fs::remove_file(dir.join("vectors.f32"));
        }
    }
    write_json_atomic(&dir.join("manifest.json"), &c.manifest)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    pub fn manifest(chunks: u32) -> Manifest {
        Manifest {
            version: FORMAT_VERSION,
            id: "project-x".into(),
            name: "x".into(),
            kind: CollectionKind::Project,
            root: "/x".into(),
            files: vec![],
            chunk_count: chunks,
            embed_model: Some("m".into()),
            dims: Some(2),
            updated_at: 1,
            skipped: 0,
            truncated: false,
        }
    }

    fn chunk(text: &str) -> Chunk {
        Chunk { source: "a.md".into(), start_line: 1, end_line: 2, heading: None, text: text.into() }
    }

    #[test]
    fn save_and_load_round_trip() {
        let dir = tempfile::tempdir().unwrap();
        let mut v = Vectors::new(2);
        v.push(&[1.0, 0.0]);
        v.push(&[0.0, 1.0]);
        let c = Collection::new(manifest(2), vec![chunk("uno"), chunk("dos")], Some(v));
        save(dir.path(), &c).unwrap();
        let back = load(dir.path()).unwrap().unwrap();
        assert_eq!(back.chunks, c.chunks);
        assert_eq!(back.semantic_model(), Some("m"));
        assert_eq!(back.bm25().search("dos", 1)[0].0, 1);
    }

    #[test]
    fn mismatched_vectors_are_dropped_and_bad_manifest_ignored() {
        let dir = tempfile::tempdir().unwrap();
        let mut v = Vectors::new(2);
        v.push(&[1.0, 0.0]);
        let c = Collection::new(manifest(2), vec![chunk("uno"), chunk("dos")], Some(v));
        assert!(c.vectors.is_none());
        save(dir.path(), &c).unwrap();
        let mut m = manifest(5);
        m.embed_model = None;
        write_json_atomic(&dir.path().join("manifest.json"), &m).unwrap();
        assert!(load(dir.path()).unwrap().is_none());
    }
}
