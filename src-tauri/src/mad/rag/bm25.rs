//! In-memory BM25 index over chunks.

use std::collections::HashMap;

use super::text::tokenize;

const K1: f32 = 1.2;
const B: f32 = 0.75;

#[derive(Debug, Default)]
pub struct Bm25 {
    postings: HashMap<String, Vec<(u32, u16)>>,
    doc_len: Vec<u32>,
    avgdl: f32,
}

impl Bm25 {
    pub fn build<I, S>(docs: I) -> Self
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let mut postings: HashMap<String, Vec<(u32, u16)>> = HashMap::new();
        let mut doc_len = Vec::new();
        for (id, doc) in docs.into_iter().enumerate() {
            let tokens = tokenize(doc.as_ref());
            doc_len.push(tokens.len() as u32);
            let mut tf: HashMap<String, u16> = HashMap::new();
            for t in tokens {
                let e = tf.entry(t).or_insert(0);
                *e = e.saturating_add(1);
            }
            for (term, count) in tf {
                postings.entry(term).or_default().push((id as u32, count));
            }
        }
        let total: u64 = doc_len.iter().map(|l| u64::from(*l)).sum();
        let avgdl = if doc_len.is_empty() { 0.0 } else { total as f32 / doc_len.len() as f32 };
        Self { postings, doc_len, avgdl }
    }

    #[cfg(test)]
    pub fn len(&self) -> usize {
        self.doc_len.len()
    }

    /// Top `k` documents for the query, best first.
    pub fn search(&self, query: &str, k: usize) -> Vec<(u32, f32)> {
        let n = self.doc_len.len() as f32;
        if n == 0.0 || k == 0 {
            return Vec::new();
        }
        let mut terms = tokenize(query);
        terms.sort();
        terms.dedup();
        let mut scores: HashMap<u32, f32> = HashMap::new();
        for term in terms {
            let Some(list) = self.postings.get(&term) else { continue };
            let df = list.len() as f32;
            let idf = ((n - df + 0.5) / (df + 0.5) + 1.0).ln();
            for (doc, tf) in list {
                let tf = f32::from(*tf);
                let dl = self.doc_len.get(*doc as usize).copied().unwrap_or(0) as f32;
                let norm = tf * (K1 + 1.0) / (tf + K1 * (1.0 - B + B * dl / self.avgdl.max(1.0)));
                *scores.entry(*doc).or_insert(0.0) += idf * norm;
            }
        }
        let mut ranked: Vec<(u32, f32)> = scores.into_iter().collect();
        ranked.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        ranked.truncate(k);
        ranked
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ranks_relevant_documents_first() {
        let docs = [
            "La aprobación de permisos usa PermissionRequest con timeout.",
            "El personaje MADI es una esfera de puntos animada.",
            "Approvals: allow, deny or always for a tool in this project.",
            "Instalación con npm install y cargo build.",
        ];
        let idx = Bm25::build(docs.iter().copied());
        assert_eq!(idx.len(), 4);
        let hits = idx.search("aprobacion de permisos", 2);
        assert_eq!(hits[0].0, 0);
        let hits = idx.search("esfera animada", 1);
        assert_eq!(hits[0].0, 1);
        assert!(idx.search("kubernetes", 3).is_empty());
    }

    #[test]
    fn empty_index() {
        assert!(Bm25::build(Vec::<&str>::new()).search("x", 3).is_empty());
    }
}
