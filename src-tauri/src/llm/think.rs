//! Hides `<think>…</think>` reasoning that some open models write inline in their answer.
//! Works on streamed deltas: a tag split across chunks is buffered until it is complete.

#[derive(Debug, Default)]
pub struct ThinkFilter {
    inside: bool,
    pending: String,
}

const OPEN: &str = "<think>";
const CLOSE: &str = "</think>";

impl ThinkFilter {
    pub fn new() -> Self {
        Self::default()
    }

    /// Returns the visible part of `chunk`.
    pub fn push(&mut self, chunk: &str) -> String {
        self.pending.push_str(chunk);
        let mut out = String::new();
        loop {
            let tag = if self.inside { CLOSE } else { OPEN };
            if let Some(pos) = self.pending.find(tag) {
                if !self.inside {
                    out.push_str(&self.pending[..pos]);
                }
                self.pending.drain(..pos + tag.len());
                self.inside = !self.inside;
                continue;
            }
            // Keep a possible partial tag at the end for the next chunk.
            let keep = partial_suffix(&self.pending, tag);
            let cut = self.pending.len() - keep;
            if !self.inside {
                out.push_str(&self.pending[..cut]);
            }
            self.pending.drain(..cut);
            break;
        }
        out
    }

    /// Flushes buffered text at the end of the stream.
    pub fn finish(&mut self) -> String {
        let rest = std::mem::take(&mut self.pending);
        if self.inside { String::new() } else { rest }
    }
}

/// Length of the longest suffix of `s` that is a proper prefix of `tag`.
fn partial_suffix(s: &str, tag: &str) -> usize {
    (1..tag.len())
        .rev()
        .find(|n| s.len() >= *n && s.is_char_boundary(s.len() - n) && tag.starts_with(&s[s.len() - n..]))
        .unwrap_or(0)
}

/// Removes complete think blocks from a full text.
pub fn strip(text: &str) -> String {
    let mut f = ThinkFilter::new();
    let mut out = f.push(text);
    out.push_str(&f.finish());
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strips_blocks_across_chunks() {
        let mut f = ThinkFilter::new();
        let mut out = String::new();
        for chunk in ["Hola <th", "ink>secreto", " largo</thi", "nk> mundo", "!"] {
            out.push_str(&f.push(chunk));
        }
        out.push_str(&f.finish());
        assert_eq!(out, "Hola  mundo!");
    }

    #[test]
    fn plain_text_passes_through() {
        assert_eq!(strip("a < b and c <t d"), "a < b and c <t d");
        assert_eq!(strip("<think>x</think>y"), "y");
        assert_eq!(strip("ñ<think>é</think>ü"), "ñü");
    }
}
