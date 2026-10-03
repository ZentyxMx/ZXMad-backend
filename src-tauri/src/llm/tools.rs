//! Client tools and the read-only project tools (`list_files`, `read_file`, `search_files`)
//! used by the chat and by MAD's agents. Everything goes through the [`Sandbox`].
//! Tool output is data for the model, never instructions.

use std::collections::BTreeMap;
use std::fs;
use std::io::Read;
use std::path::{Path, PathBuf};
use std::sync::Arc;

use futures_util::future::BoxFuture;
use serde_json::{Value, json};

use super::ToolSpec;
use super::seal::{Seal, Taint};
use crate::workspace::{Sandbox, SandboxError, is_sensitive_dir_name, is_sensitive_file_name, is_skipped_dir_name};

pub const MAX_RESULT_CHARS: usize = 24_000;
const MAX_FILE_BYTES: u64 = 2 * 1024 * 1024;
const MAX_LIST_ENTRIES: usize = 500;
const MAX_MATCHES: usize = 100;
const MAX_SCANNED_FILES: usize = 5_000;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ToolOutcome {
    pub content: String,
    pub is_error: bool,
}

impl ToolOutcome {
    pub fn ok(content: impl Into<String>) -> Self {
        Self { content: truncate(content.into()), is_error: false }
    }

    pub fn err(content: impl Into<String>) -> Self {
        Self { content: truncate(content.into()), is_error: true }
    }
}

pub fn truncate(mut s: String) -> String {
    if s.chars().count() > MAX_RESULT_CHARS {
        s = s.chars().take(MAX_RESULT_CHARS).collect();
        s.push_str("\n[truncated]");
    }
    s
}

/// A set of tools the model can call.
pub trait ToolBox: Send + Sync {
    /// Tools offered this round. Network tools must check `seal.network_allowed()`.
    fn specs(&self, seal: &Seal) -> Vec<ToolSpec>;

    fn handles(&self, name: &str) -> bool;

    /// Short, secret-free description for the UI and the audit log.
    fn describe(&self, name: &str, input: &Value) -> String;

    fn call<'a>(
        &'a self,
        name: &'a str,
        input: &'a Value,
        seal: &'a mut Seal,
    ) -> BoxFuture<'a, ToolOutcome>;
}

/// Several tool boxes behind one interface.
#[derive(Clone, Default)]
pub struct ToolList<'a>(pub Vec<&'a dyn ToolBox>);

impl ToolBox for ToolList<'_> {
    fn specs(&self, seal: &Seal) -> Vec<ToolSpec> {
        self.0.iter().flat_map(|t| t.specs(seal)).collect()
    }

    fn handles(&self, name: &str) -> bool {
        self.0.iter().any(|t| t.handles(name))
    }

    fn describe(&self, name: &str, input: &Value) -> String {
        self.0
            .iter()
            .find(|t| t.handles(name))
            .map(|t| t.describe(name, input))
            .unwrap_or_else(|| name.to_string())
    }

    fn call<'a>(
        &'a self,
        name: &'a str,
        input: &'a Value,
        seal: &'a mut Seal,
    ) -> BoxFuture<'a, ToolOutcome> {
        Box::pin(async move {
            match self.0.iter().find(|t| t.handles(name)) {
                Some(t) => t.call(name, input, seal).await,
                None => ToolOutcome::err(format!("Unknown tool: {name}")),
            }
        })
    }
}

pub fn str_arg<'a>(input: &'a Value, key: &str) -> Option<&'a str> {
    input.get(key).and_then(Value::as_str)
}

fn u64_arg(input: &Value, key: &str) -> Option<u64> {
    input.get(key).and_then(Value::as_u64)
}

/// Read-only project tools.
pub struct ReadTools {
    sandbox: Arc<Sandbox>,
}

impl ReadTools {
    pub fn new(sandbox: Arc<Sandbox>) -> Self {
        Self { sandbox }
    }

    fn resolve(&self, path: &str, seal: &mut Seal) -> Result<PathBuf, ToolOutcome> {
        self.sandbox.resolve_existing(path).map_err(|e| {
            match e {
                SandboxError::Blocked => seal.taint(Taint::SensitivePath),
                SandboxError::Outside => seal.taint(Taint::OutsideProject),
                _ => {}
            }
            ToolOutcome::err(format!("Cannot access '{path}': {e}."))
        })
    }
}

const READ_TOOLS: [&str; 3] = ["list_files", "read_file", "search_files"];

impl ToolBox for ReadTools {
    fn specs(&self, _seal: &Seal) -> Vec<ToolSpec> {
        if self.sandbox.is_empty() {
            return Vec::new();
        }
        vec![
            ToolSpec {
                name: "list_files".into(),
                description: "List files and folders of the project. Paths are relative to the project root. Generated folders (node_modules, target, dist…) and credential files are hidden.".into(),
                schema: json!({
                    "type": "object",
                    "properties": {
                        "path": { "type": "string", "description": "Folder relative to the project root. Default: the root." },
                        "depth": { "type": "integer", "description": "How many levels to descend, 1 to 4. Default 2." }
                    }
                }),
            },
            ToolSpec {
                name: "read_file".into(),
                description: "Read a text file of the project with line numbers. Long files are read in windows of lines.".into(),
                schema: json!({
                    "type": "object",
                    "properties": {
                        "path": { "type": "string", "description": "File path relative to the project root." },
                        "offset": { "type": "integer", "description": "First line to read, starting at 1. Default 1." },
                        "limit": { "type": "integer", "description": "Maximum number of lines, up to 2000. Default 400." }
                    },
                    "required": ["path"]
                }),
            },
            ToolSpec {
                name: "search_files".into(),
                description: "Search a literal text (case-insensitive) in the project's text files. Returns path:line: text matches.".into(),
                schema: json!({
                    "type": "object",
                    "properties": {
                        "query": { "type": "string", "description": "Literal text to find." },
                        "path": { "type": "string", "description": "Folder to search in. Default: the root." },
                        "glob": { "type": "string", "description": "Optional file name pattern such as *.rs or *.svelte." }
                    },
                    "required": ["query"]
                }),
            },
        ]
    }

    fn handles(&self, name: &str) -> bool {
        READ_TOOLS.contains(&name)
    }

    fn describe(&self, name: &str, input: &Value) -> String {
        match name {
            "search_files" => format!("search_files \"{}\"", str_arg(input, "query").unwrap_or("")),
            _ => format!("{name} {}", str_arg(input, "path").unwrap_or(".")),
        }
    }

    fn call<'a>(
        &'a self,
        name: &'a str,
        input: &'a Value,
        seal: &'a mut Seal,
    ) -> BoxFuture<'a, ToolOutcome> {
        Box::pin(async move {
            if !input.is_object() {
                return ToolOutcome::err("INVALID_JSON: the tool input was not a valid JSON object. Send the call again.");
            }
            let path_arg = str_arg(input, "path").unwrap_or(".").to_string();
            let target = match self.resolve(&path_arg, seal) {
                Ok(p) => p,
                Err(out) => return out,
            };
            let sandbox = self.sandbox.clone();
            let name = name.to_string();
            let input = input.clone();
            tokio::task::spawn_blocking(move || match name.as_str() {
                "list_files" => {
                    let depth = u64_arg(&input, "depth").unwrap_or(2).clamp(1, 4) as usize;
                    list_files(&sandbox, &target, depth)
                }
                "read_file" => {
                    let offset = u64_arg(&input, "offset").unwrap_or(1).max(1) as usize;
                    let limit = u64_arg(&input, "limit").unwrap_or(400).clamp(1, 2000) as usize;
                    read_file(&sandbox, &target, offset, limit)
                }
                "search_files" => match str_arg(&input, "query").map(str::trim) {
                    Some(q) if !q.is_empty() => {
                        search_files(&sandbox, &target, q, str_arg(&input, "glob"))
                    }
                    _ => ToolOutcome::err("search_files needs a non-empty 'query'."),
                },
                other => ToolOutcome::err(format!("Unknown tool: {other}")),
            })
            .await
            .unwrap_or_else(|_| ToolOutcome::err("The tool failed unexpectedly."))
        })
    }
}

fn hidden(name: &str, is_dir: bool) -> bool {
    if is_dir {
        is_sensitive_dir_name(name) || is_skipped_dir_name(name)
    } else {
        is_sensitive_file_name(name)
    }
}

/// Directory entries sorted by name, without symlinks.
fn entries(dir: &Path) -> Vec<(String, PathBuf, bool, u64)> {
    let Ok(rd) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut out: Vec<_> = rd
        .filter_map(Result::ok)
        .filter_map(|e| {
            let ft = e.file_type().ok()?;
            if ft.is_symlink() {
                return None;
            }
            let name = e.file_name().to_string_lossy().into_owned();
            let size = if ft.is_file() { e.metadata().map(|m| m.len()).unwrap_or(0) } else { 0 };
            Some((name, e.path(), ft.is_dir(), size))
        })
        .collect();
    out.sort_by(|a, b| b.2.cmp(&a.2).then_with(|| a.0.to_lowercase().cmp(&b.0.to_lowercase())));
    out
}

pub fn list_files(sandbox: &Sandbox, dir: &Path, depth: usize) -> ToolOutcome {
    if !dir.is_dir() {
        return ToolOutcome::err("Not a folder. Use read_file for files.");
    }
    let mut lines = Vec::new();
    let mut stack: Vec<(PathBuf, usize)> = vec![(dir.to_path_buf(), 0)];
    let mut truncated = false;
    while let Some((current, level)) = stack.pop() {
        let mut subdirs = Vec::new();
        for (name, path, is_dir, size) in entries(&current) {
            if hidden(&name, is_dir) {
                continue;
            }
            if lines.len() >= MAX_LIST_ENTRIES {
                truncated = true;
                break;
            }
            let rel = sandbox.display(&path);
            if is_dir {
                lines.push(format!("{rel}/"));
                if level + 1 < depth {
                    subdirs.push((path, level + 1));
                }
            } else {
                lines.push(format!("{rel} ({})", human_size(size)));
            }
        }
        stack.extend(subdirs.into_iter().rev());
    }
    if lines.is_empty() {
        return ToolOutcome::ok("(empty folder)");
    }
    if truncated {
        lines.push(format!("[only the first {MAX_LIST_ENTRIES} entries]"));
    }
    ToolOutcome::ok(lines.join("\n"))
}

fn human_size(bytes: u64) -> String {
    match bytes {
        b if b < 1024 => format!("{b} B"),
        b if b < 1024 * 1024 => format!("{:.1} KB", b as f64 / 1024.0),
        b => format!("{:.1} MB", b as f64 / (1024.0 * 1024.0)),
    }
}

/// Reads a file as UTF-8 text, refusing large or binary files.
pub fn read_text(path: &Path) -> Result<String, String> {
    let meta = fs::metadata(path).map_err(|_| "Cannot read the file.".to_string())?;
    if meta.is_dir() {
        return Err("This is a folder. Use list_files.".into());
    }
    if meta.len() > MAX_FILE_BYTES {
        return Err(format!("The file is too large ({}).", human_size(meta.len())));
    }
    let mut bytes = Vec::with_capacity(meta.len() as usize);
    fs::File::open(path)
        .and_then(|mut f| f.read_to_end(&mut bytes))
        .map_err(|_| "Cannot read the file.".to_string())?;
    if bytes.iter().take(8192).any(|b| *b == 0) {
        return Err("Binary file, not shown.".into());
    }
    Ok(String::from_utf8_lossy(&bytes).into_owned())
}

pub fn read_file(sandbox: &Sandbox, path: &Path, offset: usize, limit: usize) -> ToolOutcome {
    let text = match read_text(path) {
        Ok(t) => t,
        Err(e) => return ToolOutcome::err(e),
    };
    let total = text.lines().count();
    let mut out = String::new();
    for (i, line) in text.lines().enumerate().skip(offset - 1).take(limit) {
        out.push_str(&format!("{:>6}\t{line}\n", i + 1));
    }
    let shown_end = (offset - 1 + limit).min(total);
    let header = format!("{} — lines {}-{} of {}\n", sandbox.display(path), offset.min(total.max(1)), shown_end, total);
    if total == 0 {
        return ToolOutcome::ok(format!("{}(empty file)", header));
    }
    if offset > total {
        return ToolOutcome::err(format!("The file has only {total} lines."));
    }
    ToolOutcome::ok(format!("{header}{out}"))
}

/// `*` and `?` wildcards on a file name, case-insensitive.
pub fn glob_match(pattern: &str, name: &str) -> bool {
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    let n: Vec<char> = name.to_lowercase().chars().collect();
    let (mut pi, mut ni) = (0usize, 0usize);
    let (mut star, mut mark) = (None::<usize>, 0usize);
    while ni < n.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == n[ni]) {
            pi += 1;
            ni += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star = Some(pi);
            mark = ni;
            pi += 1;
        } else if let Some(s) = star {
            pi = s + 1;
            mark += 1;
            ni = mark;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

pub fn search_files(sandbox: &Sandbox, dir: &Path, query: &str, glob: Option<&str>) -> ToolOutcome {
    let needle = query.to_lowercase();
    let mut matches: BTreeMap<String, Vec<String>> = BTreeMap::new();
    let mut count = 0usize;
    let mut scanned = 0usize;
    let mut stack = vec![dir.to_path_buf()];
    if dir.is_file() {
        stack.clear();
    }
    let mut files: Vec<PathBuf> = if dir.is_file() { vec![dir.to_path_buf()] } else { Vec::new() };
    'walk: while let Some(current) = stack.pop() {
        for (name, path, is_dir, size) in entries(&current) {
            if hidden(&name, is_dir) {
                continue;
            }
            if is_dir {
                stack.push(path);
            } else if size <= MAX_FILE_BYTES && glob.is_none_or(|g| glob_match(g, &name)) {
                files.push(path);
                if files.len() >= MAX_SCANNED_FILES {
                    break 'walk;
                }
            }
        }
    }
    for file in files {
        scanned += 1;
        let Ok(text) = read_text(&file) else { continue };
        for (i, line) in text.lines().enumerate() {
            if line.to_lowercase().contains(&needle) {
                let snippet: String = line.trim().chars().take(200).collect();
                matches
                    .entry(sandbox.display(&file))
                    .or_default()
                    .push(format!("{}: {snippet}", i + 1));
                count += 1;
                if count >= MAX_MATCHES {
                    break;
                }
            }
        }
        if count >= MAX_MATCHES {
            break;
        }
    }
    if matches.is_empty() {
        return ToolOutcome::ok(format!("No matches for \"{query}\" in {scanned} files."));
    }
    let mut out = String::new();
    for (file, lines) in matches {
        for l in lines {
            out.push_str(&format!("{file}:{l}\n"));
        }
    }
    if count >= MAX_MATCHES {
        out.push_str(&format!("[stopped at {MAX_MATCHES} matches]\n"));
    }
    ToolOutcome::ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn project() -> (tempfile::TempDir, Arc<Sandbox>) {
        let dir = tempfile::tempdir().unwrap();
        let root = dir.path().to_path_buf();
        fs::create_dir_all(root.join("src/deep")).unwrap();
        fs::create_dir_all(root.join("node_modules/pkg")).unwrap();
        fs::write(root.join("src/main.rs"), "fn main() {\n    println!(\"Hola MAD\");\n}\n").unwrap();
        fs::write(root.join("src/deep/util.ts"), "export const hola = 1;\n").unwrap();
        fs::write(root.join("node_modules/pkg/index.js"), "hola").unwrap();
        fs::write(root.join(".env"), "HOLA=secret").unwrap();
        fs::write(root.join("logo.png"), [0u8, 1, 2, 3]).unwrap();
        (dir, Arc::new(Sandbox::new([root])))
    }

    async fn call(tools: &ReadTools, name: &str, input: Value, seal: &mut Seal) -> ToolOutcome {
        tools.call(name, &input, seal).await
    }

    #[tokio::test]
    async fn lists_without_secrets_or_generated_dirs() {
        let (_d, sb) = project();
        let tools = ReadTools::new(sb);
        let mut seal = Seal::new();
        let out = call(&tools, "list_files", json!({"depth": 3}), &mut seal).await;
        assert!(!out.is_error);
        assert!(out.content.contains("src/main.rs"));
        assert!(out.content.contains("src/deep/util.ts"));
        assert!(!out.content.contains(".env"));
        assert!(!out.content.contains("node_modules"));
        assert!(seal.network_allowed());
    }

    #[tokio::test]
    async fn reads_with_line_numbers_and_windows() {
        let (_d, sb) = project();
        let tools = ReadTools::new(sb);
        let mut seal = Seal::new();
        let out = call(&tools, "read_file", json!({"path":"src/main.rs","offset":2,"limit":1}), &mut seal).await;
        assert!(out.content.contains("     2\t    println!"));
        assert!(!out.content.contains("fn main"));
        let bin = call(&tools, "read_file", json!({"path":"logo.png"}), &mut seal).await;
        assert!(bin.is_error);
    }

    #[tokio::test]
    async fn blocked_read_taints_the_seal() {
        let (_d, sb) = project();
        let tools = ReadTools::new(sb);
        let mut seal = Seal::new();
        let out = call(&tools, "read_file", json!({"path":".env"}), &mut seal).await;
        assert!(out.is_error);
        assert!(!out.content.contains("secret"));
        assert!(!seal.network_allowed());
        let mut seal2 = Seal::new();
        let out = call(&tools, "read_file", json!({"path":"../../etc/hosts"}), &mut seal2).await;
        assert!(out.is_error);
    }

    #[tokio::test]
    async fn searches_case_insensitive_with_glob() {
        let (_d, sb) = project();
        let tools = ReadTools::new(sb);
        let mut seal = Seal::new();
        let out = call(&tools, "search_files", json!({"query":"HOLA"}), &mut seal).await;
        assert!(out.content.contains("src/main.rs:2:"));
        assert!(out.content.contains("src/deep/util.ts:1:"));
        assert!(!out.content.contains("node_modules"));
        assert!(!out.content.contains(".env"));
        let only_ts = call(&tools, "search_files", json!({"query":"hola","glob":"*.ts"}), &mut seal).await;
        assert!(!only_ts.content.contains("main.rs"));
        let invalid = call(&tools, "search_files", Value::Null, &mut seal).await;
        assert!(invalid.content.starts_with("INVALID_JSON"));
    }

    #[test]
    fn globbing() {
        assert!(glob_match("*.rs", "Main.RS"));
        assert!(glob_match("test_*.py", "test_api.py"));
        assert!(glob_match("a?c", "abc"));
        assert!(!glob_match("*.rs", "main.ts"));
        assert!(glob_match("*", "x"));
    }

    #[test]
    fn truncates_long_results() {
        let long = "x".repeat(MAX_RESULT_CHARS + 10);
        assert!(ToolOutcome::ok(long).content.ends_with("[truncated]"));
    }
}
