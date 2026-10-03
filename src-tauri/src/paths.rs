//! Where MADI keeps its data: `%LOCALAPPDATA%\MADI\` on Windows, `~/.madi/` elsewhere.
//! `MADI_DATA_DIR` overrides it (tests and development).

use std::path::PathBuf;

use crate::error::{AppError, AppResult};

pub fn data_dir() -> AppResult<PathBuf> {
    if let Some(dir) = std::env::var_os("MADI_DATA_DIR") {
        return Ok(PathBuf::from(dir));
    }
    #[cfg(windows)]
    let base = std::env::var_os("LOCALAPPDATA").map(|p| PathBuf::from(p).join("MADI"));
    #[cfg(not(windows))]
    let base = std::env::var_os("HOME").map(|p| PathBuf::from(p).join(".madi"));
    base.ok_or_else(|| AppError::Internal("no data directory available".into()))
}

/// Strips the `\\?\` prefix that `canonicalize` adds on Windows, for display only.
pub fn display_path(path: &std::path::Path) -> String {
    let s = path.to_string_lossy();
    s.strip_prefix(r"\\?\").unwrap_or(&s).to_string()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn display_path_strips_verbatim_prefix() {
        assert_eq!(display_path(std::path::Path::new(r"\\?\C:\x\y")), r"C:\x\y");
        assert_eq!(display_path(std::path::Path::new("/home/a")), "/home/a");
    }
}
