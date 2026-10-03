//! Splits files into retrievable chunks with line ranges. Prose (Markdown, text) is split
//! by headings and paragraphs, keeping the heading path; code and everything else by line
//! windows that prefer blank lines and overlap a little.

use serde::{Deserialize, Serialize};

pub const TARGET_CHARS: usize = 1_400;
pub const MAX_CHARS: usize = 2_000;
const CODE_OVERLAP_LINES: usize = 3;

#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub struct Chunk {
    /// Path relative to the collection root, with `/` separators.
    pub source: String,
    pub start_line: u32,
    pub end_line: u32,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub heading: Option<String>,
    pub text: String,
}

impl Chunk {
    /// Text used for embeddings and lexical indexing: location and heading give context.
    pub fn indexed_text(&self) -> String {
        match &self.heading {
            Some(h) => format!("{} › {}\n{}", self.source, h, self.text),
            None => format!("{}\n{}", self.source, self.text),
        }
    }
}

pub fn is_prose(path: &str) -> bool {
    let lower = path.to_lowercase();
    [".md", ".mdx", ".markdown", ".txt", ".rst", ".adoc"].iter().any(|e| lower.ends_with(e))
}

pub fn chunk_file(source: &str, text: &str) -> Vec<Chunk> {
    let text = text.replace("\r\n", "\n");
    if text.trim().is_empty() {
        return Vec::new();
    }
    if is_prose(source) { chunk_prose(source, &text) } else { chunk_lines(source, &text) }
}

/// Cuts a single over-long line into pieces on char boundaries.
fn split_long(line: &str) -> Vec<String> {
    let chars: Vec<char> = line.chars().collect();
    chars.chunks(MAX_CHARS).map(|c| c.iter().collect()).collect()
}

fn chunk_lines(source: &str, text: &str) -> Vec<Chunk> {
    // (line number, text) with over-long lines split.
    let lines: Vec<(u32, String)> = text
        .lines()
        .enumerate()
        .flat_map(|(i, l)| {
            let n = (i + 1) as u32;
            if l.chars().count() > MAX_CHARS {
                split_long(l).into_iter().map(|p| (n, p)).collect::<Vec<_>>()
            } else {
                vec![(n, l.to_string())]
            }
        })
        .collect();
    let mut chunks = Vec::new();
    let mut start = 0usize;
    while start < lines.len() {
        let mut end = start;
        let mut size = 0usize;
        let mut last_blank: Option<usize> = None;
        while end < lines.len() {
            let len = lines[end].1.chars().count() + 1;
            if size + len > MAX_CHARS && end > start {
                break;
            }
            size += len;
            if lines[end].1.trim().is_empty() && end > start {
                last_blank = Some(end);
            }
            end += 1;
            if size >= TARGET_CHARS {
                break;
            }
        }
        // Prefer ending at a blank line in the last 40 % of the window.
        if end < lines.len()
            && let Some(b) = last_blank
            && b > start + (end - start) * 3 / 5
        {
            end = b + 1;
        }
        let slice = &lines[start..end];
        let body: String = slice.iter().map(|(_, l)| l.as_str()).collect::<Vec<_>>().join("\n");
        if !body.trim().is_empty() {
            chunks.push(Chunk {
                source: source.to_string(),
                start_line: slice.first().map(|l| l.0).unwrap_or(1),
                end_line: slice.last().map(|l| l.0).unwrap_or(1),
                heading: None,
                text: body.trim_end().to_string(),
            });
        }
        if end >= lines.len() {
            break;
        }
        let next = end.saturating_sub(CODE_OVERLAP_LINES);
        start = if next > start { next } else { end };
    }
    chunks
}

fn heading_of(line: &str) -> Option<(usize, String)> {
    let trimmed = line.trim_start();
    let level = trimmed.chars().take_while(|c| *c == '#').count();
    if (1..=6).contains(&level) && trimmed.chars().nth(level) == Some(' ') {
        Some((level, trimmed[level..].trim().to_string()))
    } else {
        None
    }
}

fn chunk_prose(source: &str, text: &str) -> Vec<Chunk> {
    let mut chunks = Vec::new();
    let mut path: Vec<(usize, String)> = Vec::new();
    // Current paragraph accumulation.
    let mut buf: Vec<(u32, &str)> = Vec::new();
    let mut size = 0usize;
    let mut in_fence = false;

    let flush = |buf: &mut Vec<(u32, &str)>, size: &mut usize, path: &[(usize, String)], chunks: &mut Vec<Chunk>| {
        let body: String = buf.iter().map(|(_, l)| *l).collect::<Vec<_>>().join("\n");
        if !body.trim().is_empty() {
            let heading = if path.is_empty() {
                None
            } else {
                Some(path.iter().map(|(_, h)| h.as_str()).collect::<Vec<_>>().join(" › "))
            };
            for (i, piece) in split_text(body.trim()).into_iter().enumerate() {
                chunks.push(Chunk {
                    source: source.to_string(),
                    start_line: buf.first().map(|l| l.0).unwrap_or(1),
                    end_line: buf.last().map(|l| l.0).unwrap_or(1),
                    heading: heading.clone(),
                    text: if i == 0 { piece } else { piece.trim_start().to_string() },
                });
            }
        }
        buf.clear();
        *size = 0;
    };

    for (i, line) in text.lines().enumerate() {
        let n = (i + 1) as u32;
        if line.trim_start().starts_with("```") {
            in_fence = !in_fence;
        }
        if !in_fence
            && let Some((level, title)) = heading_of(line)
        {
            flush(&mut buf, &mut size, &path, &mut chunks);
            path.retain(|(l, _)| *l < level);
            path.push((level, title));
            continue;
        }
        let len = line.chars().count() + 1;
        let paragraph_break = line.trim().is_empty() && !in_fence;
        if size + len > TARGET_CHARS && paragraph_break {
            flush(&mut buf, &mut size, &path, &mut chunks);
            continue;
        }
        buf.push((n, line));
        size += len;
        if size > MAX_CHARS * 2 {
            flush(&mut buf, &mut size, &path, &mut chunks);
        }
    }
    flush(&mut buf, &mut size, &path, &mut chunks);
    chunks
}

/// Splits a long body into pieces of at most MAX_CHARS, preferring sentence ends.
fn split_text(body: &str) -> Vec<String> {
    if body.chars().count() <= MAX_CHARS {
        return vec![body.to_string()];
    }
    let mut out = Vec::new();
    let mut current = String::new();
    for sentence in body.split_inclusive(['.', '\n', '?', '!']) {
        if current.chars().count() + sentence.chars().count() > MAX_CHARS && !current.is_empty() {
            out.push(std::mem::take(&mut current));
        }
        if sentence.chars().count() > MAX_CHARS {
            out.extend(split_long(sentence));
        } else {
            current.push_str(sentence);
        }
    }
    if !current.trim().is_empty() {
        out.push(current);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn markdown_keeps_heading_path_and_lines() {
        let md = "# Guía\nIntro.\n\n## Instalación\nPaso uno.\n\n```bash\n# no es título\nnpm i\n```\n\n## Uso\nTexto de uso.\n";
        let chunks = chunk_file("docs/guia.md", md);
        assert_eq!(chunks.len(), 3);
        assert_eq!(chunks[0].heading.as_deref(), Some("Guía"));
        assert_eq!(chunks[1].heading.as_deref(), Some("Guía › Instalación"));
        assert!(chunks[1].text.contains("# no es título"));
        assert_eq!(chunks[2].heading.as_deref(), Some("Guía › Uso"));
        assert_eq!(chunks[2].start_line, 13);
        assert!(chunks[2].indexed_text().starts_with("docs/guia.md › Guía › Uso"));
    }

    #[test]
    fn code_windows_cover_every_line_with_overlap() {
        let code: String = (1..=400).map(|i| format!("let value_{i} = compute({i});\n")).collect();
        let chunks = chunk_file("src/a.rs", &code);
        assert!(chunks.len() > 3);
        assert_eq!(chunks[0].start_line, 1);
        assert_eq!(chunks.last().unwrap().end_line, 400);
        for w in chunks.windows(2) {
            assert!(w[1].start_line <= w[0].end_line + 1, "gap between chunks");
            assert!(w[1].start_line > w[0].start_line);
        }
        for c in &chunks {
            assert!(c.text.chars().count() <= MAX_CHARS + 100);
        }
    }

    #[test]
    fn long_lines_and_empty_files() {
        assert!(chunk_file("a.txt", "   \n\n").is_empty());
        let minified = "x".repeat(MAX_CHARS * 3);
        let chunks = chunk_file("app.min.js", &minified);
        assert_eq!(chunks.len(), 3);
        assert!(chunks.iter().all(|c| c.start_line == 1));
    }
}
