//! The goal's evidence bank: a shared blackboard where retrieval agents drop what they find.
//! Every excerpt gets a stable id (`S1`, `S2`…) that agents cite and the UI links to its file.

use std::sync::Mutex;

use super::goal::Evidence;
use super::rag::Hit;

pub const MAX_EXCERPT_CHARS: usize = 1_200;

#[derive(Default)]
pub struct EvidenceBank {
    items: Mutex<Vec<Evidence>>,
}

fn clip(s: &str) -> String {
    if s.chars().count() <= MAX_EXCERPT_CHARS {
        s.to_string()
    } else {
        s.chars().take(MAX_EXCERPT_CHARS - 1).collect::<String>() + "…"
    }
}

impl EvidenceBank {
    pub fn new(existing: Vec<Evidence>) -> Self {
        Self { items: Mutex::new(existing) }
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, Vec<Evidence>> {
        self.items.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Registers hits, reusing ids of excerpts already in the bank. Returns the evidence for
    /// each hit (in order) and the subset that is new.
    pub fn add(&self, hits: &[Hit], task_id: &str, root_of: impl Fn(&str) -> String) -> (Vec<Evidence>, Vec<Evidence>) {
        let mut items = self.lock();
        let mut all = Vec::with_capacity(hits.len());
        let mut fresh = Vec::new();
        for h in hits {
            let existing = items.iter().find(|e| {
                e.collection == h.collection
                    && e.source == h.chunk.source
                    && e.start_line == h.chunk.start_line
                    && e.end_line == h.chunk.end_line
            });
            match existing {
                Some(e) => all.push(e.clone()),
                None => {
                    let ev = Evidence {
                        id: format!("S{}", items.len() + 1),
                        collection: h.collection.clone(),
                        collection_name: h.collection_name.clone(),
                        source: h.chunk.source.clone(),
                        start_line: h.chunk.start_line,
                        end_line: h.chunk.end_line,
                        heading: h.chunk.heading.clone(),
                        excerpt: clip(&h.chunk.text),
                        task_id: task_id.to_string(),
                        root: root_of(&h.collection),
                    };
                    items.push(ev.clone());
                    fresh.push(ev.clone());
                    all.push(ev);
                }
            }
        }
        (all, fresh)
    }

    pub fn all(&self) -> Vec<Evidence> {
        self.lock().clone()
    }

    pub fn is_empty(&self) -> bool {
        self.lock().is_empty()
    }
}

/// Formats evidence for a model: id, location and excerpt.
pub fn format_for_model(items: &[Evidence], with_excerpt: bool) -> String {
    let mut out = String::new();
    for e in items {
        let heading = e.heading.as_deref().map(|h| format!(" — {h}")).unwrap_or_default();
        out.push_str(&format!(
            "[{}] {}:{}-{} ({}){}\n",
            e.id, e.source, e.start_line, e.end_line, e.collection_name, heading
        ));
        if with_excerpt {
            out.push_str(&e.excerpt);
            out.push_str("\n---\n");
        }
    }
    out
}

/// Ids like `S3` cited in a text, in order of first appearance.
pub fn cited_ids(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    let bytes = text.as_bytes();
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] == b'[' {
            let rest = &text[i + 1..];
            // Accept [S1], [S1, S2] and [S1][S2].
            if let Some(end) = rest.find(']') {
                for part in rest[..end].split([',', ' ', ';']) {
                    let p = part.trim();
                    if p.len() >= 2
                        && p.starts_with('S')
                        && p[1..].chars().all(|c| c.is_ascii_digit())
                        && !out.iter().any(|o| o == p)
                    {
                        out.push(p.to_string());
                    }
                }
                i += end + 1;
                continue;
            }
        }
        i += 1;
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::mad::rag::chunk::Chunk;

    fn hit(source: &str, start: u32) -> Hit {
        Hit {
            collection: "c".into(),
            collection_name: "demo".into(),
            chunk: Chunk { source: source.into(), start_line: start, end_line: start + 9, heading: Some("H".into()), text: "texto".into() },
            score: 1.0,
            lexical: true,
            semantic: false,
        }
    }

    #[test]
    fn assigns_stable_ids_and_dedupes() {
        let bank = EvidenceBank::default();
        let (all, fresh) = bank.add(&[hit("a.md", 1), hit("b.md", 1)], "t1", |_| "/root".into());
        assert_eq!(all.iter().map(|e| e.id.as_str()).collect::<Vec<_>>(), vec!["S1", "S2"]);
        assert_eq!(fresh.len(), 2);
        let (all, fresh) = bank.add(&[hit("b.md", 1), hit("c.md", 5)], "t2", |_| "/root".into());
        assert_eq!(all[0].id, "S2");
        assert_eq!(all[1].id, "S3");
        assert_eq!(fresh.len(), 1);
        assert_eq!(bank.all().len(), 3);
        let text = format_for_model(&bank.all()[..1], true);
        assert!(text.starts_with("[S1] a.md:1-10 (demo) — H\ntexto"));
    }

    #[test]
    fn finds_citations() {
        assert_eq!(cited_ids("Según [S2] y [S1, S3] … [S2][S10]. [x] [S] [Sa]"), vec!["S2", "S1", "S3", "S10"]);
        assert!(cited_ids("sin citas").is_empty());
        assert!(cited_ids("[abierto").is_empty());
    }
}
