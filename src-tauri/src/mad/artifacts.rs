//! Artifacts: files MAD produces, kept under `mad/artifacts/<goal>/`. Names are sanitized
//! and never overwrite each other.

use std::path::{Path, PathBuf};

use super::goal::{Artifact, ArtifactKind};
use super::rag::now_ms;
use crate::atomic::write_atomic;
use crate::error::{AppError, AppResult};

pub const MAX_PREVIEW_BYTES: u64 = 2 * 1024 * 1024;

/// Lowercase ASCII slug for file names.
pub fn slug(text: &str) -> String {
    let folded: String = text.chars().map(super::rag::text::fold).collect();
    let mut out = String::new();
    for c in folded.to_lowercase().chars() {
        if c.is_ascii_alphanumeric() {
            out.push(c);
        } else if !out.ends_with('-') && !out.is_empty() {
            out.push('-');
        }
        if out.len() >= 60 {
            break;
        }
    }
    let out = out.trim_matches('-').to_string();
    if out.is_empty() { "documento".into() } else { out }
}

pub struct ArtifactStore {
    root: PathBuf,
}

impl ArtifactStore {
    pub fn new(root: PathBuf) -> Self {
        Self { root }
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn goal_dir(&self, goal_id: &str) -> PathBuf {
        self.root.join(goal_id)
    }

    /// Writes a text artifact with a unique, sanitized name.
    pub fn write_text(&self, goal_id: &str, task_id: &str, title: &str, kind: ArtifactKind, text: &str) -> AppResult<Artifact> {
        let ext = match kind {
            ArtifactKind::Markdown => "md",
            ArtifactKind::Text => "txt",
            ArtifactKind::Json => "json",
        };
        let dir = self.goal_dir(goal_id);
        std::fs::create_dir_all(&dir)?;
        let base = slug(title);
        let mut name = format!("{base}.{ext}");
        let mut n = 2;
        while dir.join(&name).exists() {
            name = format!("{base}-{n}.{ext}");
            n += 1;
        }
        let path = dir.join(&name);
        write_atomic(&path, text.as_bytes())?;
        Ok(Artifact {
            id: format!("a-{}", uuid::Uuid::new_v4().simple()),
            task_id: task_id.to_string(),
            name,
            kind,
            size: text.len() as u64,
            path: crate::paths::display_path(&path),
            created_at: now_ms(),
        })
    }

    /// Reads a text artifact for preview, only from inside the artifacts folder.
    pub fn read_text(&self, artifact: &Artifact) -> AppResult<String> {
        let path = self.inside(&artifact.path)?;
        let meta = std::fs::metadata(&path)?;
        if meta.len() > MAX_PREVIEW_BYTES {
            return Err(AppError::invalid("the artifact is too large to preview"));
        }
        Ok(String::from_utf8_lossy(&std::fs::read(&path)?).into_owned())
    }

    /// Canonical path of an artifact, refusing anything outside the artifacts folder.
    pub fn inside(&self, path: &str) -> AppResult<PathBuf> {
        let canon = Path::new(path).canonicalize()?;
        let root = self.root.canonicalize()?;
        if canon.starts_with(&root) {
            Ok(canon)
        } else {
            Err(AppError::invalid("path outside the artifacts folder"))
        }
    }

    pub fn remove_goal(&self, goal_id: &str) -> AppResult<()> {
        let dir = self.goal_dir(goal_id);
        if dir.starts_with(&self.root) && dir.exists() {
            std::fs::remove_dir_all(dir)?;
        }
        Ok(())
    }

    /// Copies an artifact to a destination the user chose in a save dialog.
    pub fn save_as(&self, artifact: &Artifact, dest: &Path) -> AppResult<()> {
        let src = self.inside(&artifact.path)?;
        if !dest.is_absolute() {
            return Err(AppError::invalid("the destination must be an absolute path"));
        }
        let name = dest.file_name().map(|n| n.to_string_lossy().into_owned()).unwrap_or_default();
        if crate::workspace::is_blocked_for_write(dest) || name.is_empty() {
            return Err(AppError::invalid("that destination is not allowed"));
        }
        std::fs::copy(src, dest)?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn slugs() {
        assert_eq!(slug("Guía de Aprobaciones: ¡Paso 1!"), "guia-de-aprobaciones-paso-1");
        assert_eq!(slug("***"), "documento");
    }

    #[test]
    fn writes_unique_names_and_reads_inside_only() {
        let dir = tempfile::tempdir().unwrap();
        let store = ArtifactStore::new(dir.path().join("artifacts"));
        let a = store.write_text("g1", "t1", "Informe final", ArtifactKind::Markdown, "# Hola").unwrap();
        let b = store.write_text("g1", "t1", "Informe final", ArtifactKind::Markdown, "# Otra").unwrap();
        assert_eq!(a.name, "informe-final.md");
        assert_eq!(b.name, "informe-final-2.md");
        assert_eq!(store.read_text(&a).unwrap(), "# Hola");
        let outside = dir.path().join("x.md");
        std::fs::write(&outside, "x").unwrap();
        let evil = Artifact { path: outside.to_string_lossy().into_owned(), ..a.clone() };
        assert!(store.read_text(&evil).is_err());
        let dest = dir.path().join("copia.md");
        store.save_as(&a, &dest).unwrap();
        assert_eq!(std::fs::read_to_string(dest).unwrap(), "# Hola");
        assert!(store.save_as(&a, &dir.path().join(".env")).is_err());
        store.remove_goal("g1").unwrap();
        assert!(!store.goal_dir("g1").exists());
    }
}
