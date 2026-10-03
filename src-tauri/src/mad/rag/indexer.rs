//! Incremental indexing. A scan lists indexable text files (respecting the sandbox's blocked
//! and generated folders); files whose size and modification time did not change keep their
//! chunks and vectors, the rest are read and chunked again.

use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;

use super::chunk::{Chunk, chunk_file};
use super::store::{Collection, FileEntry};
use crate::workspace::{is_sensitive_dir_name, is_sensitive_file_name, is_skipped_dir_name};

pub const MAX_FILES: usize = 20_000;
pub const MAX_CHUNKS: usize = 60_000;
pub const MAX_FILE_BYTES: u64 = 1024 * 1024;

const EXTENSIONS: &[&str] = &[
    "md", "mdx", "markdown", "txt", "rst", "adoc", "rs", "ts", "tsx", "js", "jsx", "mjs", "cjs",
    "svelte", "vue", "py", "go", "java", "kt", "kts", "cs", "php", "rb", "swift", "c", "h",
    "cc", "cpp", "hpp", "sql", "json", "yaml", "yml", "toml", "ini", "html", "css", "scss",
    "sh", "ps1", "dart", "lua", "r", "scala", "graphql", "proto", "tf", "xml", "csv",
];

const NAMES: &[&str] = &["dockerfile", "makefile", "readme", "license", "changelog", "procfile"];

const LOCKFILES: &[&str] = &[
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "cargo.lock", "poetry.lock",
    "composer.lock", "gemfile.lock", "go.sum", "uv.lock",
];

pub fn is_indexable(name: &str) -> bool {
    let lower = name.to_lowercase();
    if is_sensitive_file_name(&lower) || LOCKFILES.contains(&lower.as_str()) || lower.ends_with(".min.js") {
        return false;
    }
    if NAMES.contains(&lower.as_str()) {
        return true;
    }
    lower.rsplit_once('.').is_some_and(|(_, ext)| EXTENSIONS.contains(&ext))
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ScannedFile {
    pub rel: String,
    pub abs: PathBuf,
    pub size: u64,
    pub mtime: u64,
}

#[derive(Debug, Default)]
pub struct Scan {
    pub files: Vec<ScannedFile>,
    pub skipped: u32,
    pub truncated: bool,
}

/// Lists indexable files under `root`, sorted by path. Symlinks are not followed.
pub fn scan(root: &Path) -> Scan {
    let mut out = Scan::default();
    let mut stack = vec![root.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = fs::read_dir(&dir) else { continue };
        for entry in entries.filter_map(Result::ok) {
            let Ok(ft) = entry.file_type() else { continue };
            if ft.is_symlink() {
                continue;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            let path = entry.path();
            if ft.is_dir() {
                if !is_sensitive_dir_name(&name) && !is_skipped_dir_name(&name) && !name.starts_with('.') {
                    stack.push(path);
                }
                continue;
            }
            if !is_indexable(&name) {
                continue;
            }
            let Ok(meta) = entry.metadata() else { continue };
            if meta.len() > MAX_FILE_BYTES || meta.len() == 0 {
                out.skipped += 1;
                continue;
            }
            if out.files.len() >= MAX_FILES {
                out.truncated = true;
                continue;
            }
            let mtime = meta
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_millis() as u64)
                .unwrap_or(0);
            let rel = path
                .strip_prefix(root)
                .map(|p| p.components().map(|c| c.as_os_str().to_string_lossy()).collect::<Vec<_>>().join("/"))
                .unwrap_or_else(|_| name.clone());
            out.files.push(ScannedFile { rel, abs: path, size: meta.len(), mtime });
        }
    }
    out.files.sort_by(|a, b| a.rel.cmp(&b.rel));
    out
}

/// Where a chunk's vector comes from in the new index.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum VectorSource {
    /// Row of the previous collection.
    Old(u32),
    /// Needs a new embedding.
    New,
}

#[derive(Debug, Default)]
pub struct Draft {
    pub files: Vec<FileEntry>,
    pub chunks: Vec<Chunk>,
    pub sources: Vec<VectorSource>,
    pub reused_files: usize,
    pub skipped: u32,
    pub truncated: bool,
}

fn read_text(path: &Path) -> Option<String> {
    let bytes = fs::read(path).ok()?;
    if bytes.iter().take(8192).any(|b| *b == 0) {
        return None;
    }
    Some(String::from_utf8_lossy(&bytes).into_owned())
}

/// Builds the new chunk list. `reuse_vectors` is false when the embedding model changed.
pub fn draft(scan: Scan, old: Option<&Collection>, reuse_vectors: bool, mut progress: impl FnMut(usize, usize)) -> Draft {
    let mut d = Draft { skipped: scan.skipped, truncated: scan.truncated, ..Draft::default() };
    let total = scan.files.len();
    let old_files: std::collections::HashMap<&str, &FileEntry> = old
        .map(|c| c.manifest.files.iter().map(|f| (f.path.as_str(), f)).collect())
        .unwrap_or_default();
    let old_has_vectors = old.is_some_and(|c| c.vectors.is_some());

    for (i, file) in scan.files.into_iter().enumerate() {
        if i % 50 == 0 {
            progress(i, total);
        }
        if d.chunks.len() >= MAX_CHUNKS {
            d.truncated = true;
            break;
        }
        let first = d.chunks.len() as u32;
        let unchanged = old_files
            .get(file.rel.as_str())
            .filter(|f| f.size == file.size && f.mtime == file.mtime);
        let (chunks, sources): (Vec<Chunk>, Vec<VectorSource>) = match (unchanged, old) {
            (Some(prev), Some(c)) => {
                d.reused_files += 1;
                let start = prev.first_chunk as usize;
                let end = start + prev.chunk_count as usize;
                let chunks = c.chunks.get(start..end).map(<[Chunk]>::to_vec).unwrap_or_default();
                let sources = (start..start + chunks.len())
                    .map(|row| {
                        if reuse_vectors && old_has_vectors { VectorSource::Old(row as u32) } else { VectorSource::New }
                    })
                    .collect();
                (chunks, sources)
            }
            _ => match read_text(&file.abs) {
                Some(text) => {
                    let chunks = chunk_file(&file.rel, &text);
                    let n = chunks.len();
                    (chunks, vec![VectorSource::New; n])
                }
                None => {
                    d.skipped += 1;
                    continue;
                }
            },
        };
        let room = MAX_CHUNKS - d.chunks.len();
        let take = chunks.len().min(room);
        if take < chunks.len() {
            d.truncated = true;
        }
        d.files.push(FileEntry {
            path: file.rel,
            size: file.size,
            mtime: file.mtime,
            first_chunk: first,
            chunk_count: take as u32,
        });
        d.chunks.extend(chunks.into_iter().take(take));
        d.sources.extend(sources.into_iter().take(take));
    }
    progress(total, total);
    d
}

#[cfg(test)]
mod tests {
    use super::super::store::{CollectionKind, FORMAT_VERSION, Manifest};
    use super::super::vector::Vectors;
    use super::*;

    fn project() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        let r = dir.path();
        fs::create_dir_all(r.join("src")).unwrap();
        fs::create_dir_all(r.join("node_modules/x")).unwrap();
        fs::create_dir_all(r.join(".git")).unwrap();
        fs::write(r.join("README.md"), "# Proyecto\nDescripción del proyecto MAD.\n").unwrap();
        fs::write(r.join("src/main.rs"), "fn main() {}\n").unwrap();
        fs::write(r.join(".env"), "SECRET=1").unwrap();
        fs::write(r.join("package-lock.json"), "{}").unwrap();
        fs::write(r.join("node_modules/x/index.js"), "x").unwrap();
        fs::write(r.join(".git/config"), "x").unwrap();
        fs::write(r.join("logo.png"), [0u8, 1]).unwrap();
        dir
    }

    #[test]
    fn scans_only_indexable_safe_files() {
        let dir = project();
        let s = scan(dir.path());
        let rels: Vec<_> = s.files.iter().map(|f| f.rel.as_str()).collect();
        assert_eq!(rels, vec!["README.md", "src/main.rs"]);
    }

    #[test]
    fn reuses_unchanged_files_and_their_vectors() {
        let dir = project();
        let first = draft(scan(dir.path()), None, true, |_, _| {});
        assert_eq!(first.reused_files, 0);
        assert!(first.sources.iter().all(|s| *s == VectorSource::New));
        let n = first.chunks.len();
        let mut vectors = Vectors::new(2);
        for _ in 0..n {
            vectors.push(&[1.0, 0.0]);
        }
        let old = Collection::new(
            Manifest {
                version: FORMAT_VERSION,
                id: "p".into(),
                name: "p".into(),
                kind: CollectionKind::Project,
                root: String::new(),
                files: first.files.clone(),
                chunk_count: n as u32,
                embed_model: Some("m".into()),
                dims: Some(2),
                updated_at: 0,
                skipped: 0,
                truncated: false,
            },
            first.chunks.clone(),
            Some(vectors),
        );
        fs::write(dir.path().join("src/main.rs"), "fn main() { println!(\"cambio\"); }\n").unwrap();
        let second = draft(scan(dir.path()), Some(&old), true, |_, _| {});
        assert_eq!(second.reused_files, 1);
        assert!(matches!(second.sources[0], VectorSource::Old(0)));
        assert_eq!(*second.sources.last().unwrap(), VectorSource::New);
        let third = draft(scan(dir.path()), Some(&old), false, |_, _| {});
        assert!(third.sources.iter().all(|s| *s == VectorSource::New));
    }

    #[test]
    fn indexable_names() {
        assert!(is_indexable("Dockerfile"));
        assert!(is_indexable("app.svelte"));
        assert!(!is_indexable("bundle.min.js"));
        assert!(!is_indexable("Cargo.lock"));
        assert!(!is_indexable("server.key"));
        assert!(!is_indexable("photo.jpg"));
    }
}
