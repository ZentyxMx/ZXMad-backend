//! Path sandbox shared by the chat and every MAD agent.
//!
//! Only folders the user chose are reachable. Paths are canonicalized, so `..` and symlinks
//! cannot escape a root. Credentials and key material are blocked for reading and writing;
//! writing additionally excludes `.git/`, lockfiles and Claude Code / MCP configuration.

use std::path::{Component, Path, PathBuf};

#[derive(Debug, thiserror::Error, Clone, PartialEq, Eq)]
pub enum SandboxError {
    #[error("no project folder is available")]
    NoRoot,
    #[error("the path is outside the project folders")]
    Outside,
    #[error("the path is blocked for safety")]
    Blocked,
    #[error("the path does not exist")]
    Missing,
    #[error("invalid path")]
    Invalid,
}

#[derive(Debug, Clone, Default)]
pub struct Sandbox {
    roots: Vec<PathBuf>,
}

/// Folders that are never read or written, wherever they appear in a path.
const SENSITIVE_DIRS: &[&str] = &[
    ".ssh", ".aws", ".gnupg", ".azure", ".kube", ".docker", "gcloud", ".git",
    ".password-store", ".terraform.d",
];

const SENSITIVE_FILES: &[&str] = &[
    ".npmrc", ".pypirc", ".netrc", "_netrc", ".git-credentials", ".htpasswd", "credentials",
    "credentials.json", ".pgpass", ".my.cnf", ".boto", ".s3cfg", "keystore",
];

const SENSITIVE_PREFIXES: &[&str] = &[
    ".env", "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519", "secrets.", "service-account",
    "serviceaccount",
];

const SENSITIVE_SUFFIXES: &[&str] = &[
    ".pem", ".key", ".p12", ".pfx", ".jks", ".keystore", ".kdbx", ".ppk", ".gpg", ".tfstate",
    ".tfvars",
];

const LOCKFILES: &[&str] = &[
    "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "bun.lockb", "bun.lock", "cargo.lock",
    "poetry.lock", "uv.lock", "pipfile.lock", "composer.lock", "gemfile.lock", "go.sum",
];

/// Heavy or generated folders skipped by listing and search (still readable by exact path).
const SKIPPED_DIRS: &[&str] = &[
    "node_modules", "target", "dist", "build", ".svelte-kit", ".next", ".nuxt", "__pycache__",
    ".venv", "venv", ".idea", ".turbo", ".cache", "coverage",
];

fn lower(s: &std::ffi::OsStr) -> String {
    s.to_string_lossy().to_lowercase()
}

pub fn is_sensitive_file_name(name: &str) -> bool {
    let n = name.to_lowercase();
    SENSITIVE_FILES.contains(&n.as_str())
        || SENSITIVE_PREFIXES.iter().any(|p| n.starts_with(p))
        || SENSITIVE_SUFFIXES.iter().any(|s| n.ends_with(s))
}

pub fn is_sensitive_dir_name(name: &str) -> bool {
    SENSITIVE_DIRS.contains(&name.to_lowercase().as_str())
}

pub fn is_skipped_dir_name(name: &str) -> bool {
    SKIPPED_DIRS.contains(&name.to_lowercase().as_str())
}

/// True when any folder in the path is sensitive or the file name is.
pub fn is_blocked_for_read(path: &Path) -> bool {
    let comps: Vec<String> = path
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => Some(lower(s)),
            _ => None,
        })
        .collect();
    let Some((last, dirs)) = comps.split_last() else {
        return false;
    };
    dirs.iter().any(|d| is_sensitive_dir_name(d))
        || is_sensitive_dir_name(last)
        || is_sensitive_file_name(last)
}

pub fn is_blocked_for_write(rel: &Path) -> bool {
    if is_blocked_for_read(rel) {
        return true;
    }
    let comps: Vec<String> = rel
        .components()
        .filter_map(|c| match c {
            Component::Normal(s) => Some(lower(s)),
            _ => None,
        })
        .collect();
    let Some(last) = comps.last() else {
        return true;
    };
    if LOCKFILES.contains(&last.as_str()) || last == ".mcp.json" {
        return true;
    }
    // Claude Code settings: `.claude/settings.json` and `.claude/settings.local.json`.
    comps.len() >= 2
        && comps[comps.len() - 2] == ".claude"
        && (last == "settings.json" || last == "settings.local.json")
}

impl Sandbox {
    /// Keeps the roots that exist and are folders, canonicalized and without duplicates.
    pub fn new<I: IntoIterator<Item = PathBuf>>(roots: I) -> Self {
        let mut out: Vec<PathBuf> = Vec::new();
        for root in roots {
            if let Ok(canon) = root.canonicalize()
                && canon.is_dir()
                && !out.contains(&canon)
            {
                out.push(canon);
            }
        }
        Self { roots: out }
    }

    pub fn roots(&self) -> &[PathBuf] {
        &self.roots
    }

    pub fn primary(&self) -> Option<&Path> {
        self.roots.first().map(PathBuf::as_path)
    }

    pub fn is_empty(&self) -> bool {
        self.roots.is_empty()
    }

    fn root_of(&self, canon: &Path) -> Option<&Path> {
        self.roots
            .iter()
            .find(|r| canon.starts_with(r))
            .map(PathBuf::as_path)
    }

    fn candidate(&self, input: &str) -> Result<PathBuf, SandboxError> {
        let primary = self.primary().ok_or(SandboxError::NoRoot)?;
        let trimmed = input.trim();
        if trimmed.contains('\0') {
            return Err(SandboxError::Invalid);
        }
        if trimmed.is_empty() || trimmed == "." || trimmed == "/" {
            return Ok(primary.to_path_buf());
        }
        let p = Path::new(trimmed);
        if p.is_absolute() {
            Ok(p.to_path_buf())
        } else {
            Ok(primary.join(p))
        }
    }

    /// Resolves an existing file or folder for reading.
    pub fn resolve_existing(&self, input: &str) -> Result<PathBuf, SandboxError> {
        let candidate = self.candidate(input)?;
        let canon = candidate.canonicalize().map_err(|_| SandboxError::Missing)?;
        let root = self.root_of(&canon).ok_or(SandboxError::Outside)?;
        let rel = canon.strip_prefix(root).map_err(|_| SandboxError::Outside)?;
        if is_blocked_for_read(rel) {
            return Err(SandboxError::Blocked);
        }
        Ok(canon)
    }

    /// Resolves a path that may not exist yet, for writing. The deepest existing ancestor is
    /// canonicalized and must be inside a root; the rest must not climb with `..`.
    // Used by the code agent's write tools (phase 11.3a); tested here already.
    #[allow(dead_code)]
    pub fn resolve_for_write(&self, input: &str) -> Result<PathBuf, SandboxError> {
        let candidate = self.candidate(input)?;
        let mut existing = candidate.as_path();
        let mut tail: Vec<std::ffi::OsString> = Vec::new();
        while !existing.exists() {
            let name = existing.file_name().ok_or(SandboxError::Invalid)?;
            tail.push(name.to_os_string());
            existing = existing.parent().ok_or(SandboxError::Invalid)?;
        }
        if tail.iter().any(|t| t == ".." || t == ".") {
            return Err(SandboxError::Invalid);
        }
        let mut canon = existing.canonicalize().map_err(|_| SandboxError::Missing)?;
        for part in tail.iter().rev() {
            canon.push(part);
        }
        let root = self.root_of(&canon).ok_or(SandboxError::Outside)?;
        let rel = canon.strip_prefix(root).map_err(|_| SandboxError::Outside)?;
        if rel.as_os_str().is_empty() || is_blocked_for_write(rel) {
            return Err(SandboxError::Blocked);
        }
        Ok(canon)
    }

    /// Path relative to its root with `/` separators, for prompts and the UI.
    pub fn display(&self, path: &Path) -> String {
        match self.root_of(path).and_then(|r| path.strip_prefix(r).ok()) {
            Some(rel) if rel.as_os_str().is_empty() => ".".into(),
            Some(rel) => rel
                .components()
                .map(|c| c.as_os_str().to_string_lossy())
                .collect::<Vec<_>>()
                .join("/"),
            None => path
                .file_name()
                .map(|n| n.to_string_lossy().into_owned())
                .unwrap_or_default(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    fn project() -> (tempfile::TempDir, Sandbox) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path();
        fs::create_dir_all(root.join("src")).unwrap();
        fs::write(root.join("src/main.rs"), "fn main() {}").unwrap();
        fs::write(root.join(".env"), "SECRET=1").unwrap();
        fs::write(root.join(".env.local"), "SECRET=1").unwrap();
        fs::create_dir_all(root.join(".git")).unwrap();
        fs::write(root.join(".git/config"), "[remote]").unwrap();
        fs::write(root.join("server.pem"), "key").unwrap();
        let sb = Sandbox::new([root.to_path_buf()]);
        (dir, sb)
    }

    #[test]
    fn reads_inside_root() {
        let (_d, sb) = project();
        let p = sb.resolve_existing("src/main.rs").unwrap();
        assert_eq!(sb.display(&p), "src/main.rs");
        assert_eq!(sb.display(&sb.resolve_existing("").unwrap()), ".");
    }

    #[test]
    fn blocks_secrets_and_git() {
        let (_d, sb) = project();
        for p in [".env", ".env.local", ".git/config", "server.pem", "SERVER.PEM"] {
            let r = sb.resolve_existing(p);
            assert!(
                matches!(r, Err(SandboxError::Blocked) | Err(SandboxError::Missing)),
                "{p}: {r:?}"
            );
        }
        assert_eq!(sb.resolve_existing(".env"), Err(SandboxError::Blocked));
    }

    #[test]
    fn rejects_escapes() {
        let (dir, sb) = project();
        let outside = dir.path().parent().unwrap();
        assert_eq!(sb.resolve_existing("../"), Err(SandboxError::Outside));
        assert_eq!(
            sb.resolve_existing(&outside.to_string_lossy()),
            Err(SandboxError::Outside)
        );
        assert_eq!(sb.resolve_for_write("src/../../x.txt"), Err(SandboxError::Outside));
        // Windows resolves `..` lexically and reports Outside; Unix stops at the missing
        // folder and reports Invalid. Both are refusals.
        assert!(sb.resolve_for_write("new/../../x.txt").is_err());
    }

    #[test]
    fn write_rules() {
        let (_d, sb) = project();
        assert!(sb.resolve_for_write("src/new_dir/new.rs").is_ok());
        for p in [
            "package-lock.json", "Cargo.lock", ".git/HEAD", ".claude/settings.json",
            ".claude/settings.local.json", ".mcp.json", ".env.production", "",
        ] {
            assert!(sb.resolve_for_write(p).is_err(), "{p} should be blocked");
        }
        assert!(sb.resolve_for_write(".claude/agents/x.md").is_ok());
    }

    #[test]
    fn no_roots_means_nothing() {
        let sb = Sandbox::new(Vec::<PathBuf>::new());
        assert_eq!(sb.resolve_existing("a"), Err(SandboxError::NoRoot));
    }

    #[test]
    fn sensitive_names() {
        assert!(is_sensitive_file_name("id_ed25519.pub"));
        assert!(is_sensitive_file_name("prod.tfvars"));
        assert!(!is_sensitive_file_name("environment.ts"));
        assert!(!is_sensitive_file_name("keys.rs"));
        assert!(is_blocked_for_read(Path::new("home/.ssh/config")));
        assert!(!is_blocked_for_read(Path::new("src/lib.rs")));
    }
}
