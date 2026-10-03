//! Rank fusion. Reciprocal Rank Fusion mixes the lexical (BM25) and semantic (vector)
//! rankings without having to calibrate their scores.

use std::collections::HashMap;

pub const RRF_K: f32 = 60.0;

/// Fuses ranked lists of (doc, score). Returns (doc, fused score, in which lists it appeared)
/// best first.
pub fn rrf(lists: &[&[(u32, f32)]], limit: usize) -> Vec<(u32, f32, u8)> {
    let mut acc: HashMap<u32, (f32, u8)> = HashMap::new();
    for (li, list) in lists.iter().enumerate() {
        for (rank, (doc, _)) in list.iter().enumerate() {
            let e = acc.entry(*doc).or_insert((0.0, 0));
            e.0 += 1.0 / (RRF_K + rank as f32 + 1.0);
            e.1 |= 1 << li.min(7);
        }
    }
    let mut out: Vec<(u32, f32, u8)> = acc.into_iter().map(|(d, (s, m))| (d, s, m)).collect();
    out.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
    out.truncate(limit);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn documents_in_both_lists_win() {
        let lexical = [(1, 9.0), (2, 5.0), (3, 1.0)];
        let semantic = [(3, 0.9), (1, 0.8), (4, 0.7)];
        let fused = rrf(&[&lexical, &semantic], 10);
        assert_eq!(fused[0].0, 1);
        assert_eq!(fused[0].2, 0b11);
        assert_eq!(fused[1].0, 3);
        let four = fused.iter().find(|f| f.0 == 4).unwrap();
        assert_eq!(four.2, 0b10);
        assert_eq!(rrf(&[&lexical], 2).len(), 2);
    }
}
