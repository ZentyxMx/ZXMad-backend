//! Dense vectors, normalized to unit length so cosine similarity is a dot product.
//! Stored as little-endian f32, row-major. Brute-force search is fast enough for the
//! chunk counts MAD indexes (tens of thousands).

#[derive(Debug, Clone, Default, PartialEq)]
pub struct Vectors {
    dims: usize,
    data: Vec<f32>,
}

pub fn normalize(v: &mut [f32]) {
    let norm = v.iter().map(|x| x * x).sum::<f32>().sqrt();
    if norm > 0.0 && norm.is_finite() {
        for x in v.iter_mut() {
            *x /= norm;
        }
    }
}

impl Vectors {
    pub fn new(dims: usize) -> Self {
        Self { dims, data: Vec::new() }
    }

    pub fn dims(&self) -> usize {
        self.dims
    }

    pub fn len(&self) -> usize {
        if self.dims == 0 { 0 } else { self.data.len() / self.dims }
    }

    pub fn row(&self, i: usize) -> Option<&[f32]> {
        self.data.get(i * self.dims..(i + 1) * self.dims)
    }

    /// Appends a vector (normalized). Returns false when the dimension does not match.
    pub fn push(&mut self, v: &[f32]) -> bool {
        if v.len() != self.dims || v.iter().any(|x| !x.is_finite()) {
            return false;
        }
        let mut row = v.to_vec();
        normalize(&mut row);
        self.data.extend_from_slice(&row);
        true
    }

    pub fn extend_from(&mut self, other: &Vectors, row: usize) -> bool {
        match other.row(row) {
            Some(r) if other.dims == self.dims => {
                self.data.extend_from_slice(r);
                true
            }
            _ => false,
        }
    }

    pub fn top_k(&self, query: &[f32], k: usize) -> Vec<(u32, f32)> {
        if query.len() != self.dims || k == 0 {
            return Vec::new();
        }
        let mut q = query.to_vec();
        normalize(&mut q);
        let mut scored: Vec<(u32, f32)> = self
            .data
            .chunks_exact(self.dims)
            .enumerate()
            .map(|(i, row)| (i as u32, row.iter().zip(&q).map(|(a, b)| a * b).sum::<f32>()))
            .collect();
        let k = k.min(scored.len());
        if k == 0 {
            return Vec::new();
        }
        scored.select_nth_unstable_by(k - 1, |a, b| b.1.total_cmp(&a.1));
        scored.truncate(k);
        scored.sort_by(|a, b| b.1.total_cmp(&a.1).then(a.0.cmp(&b.0)));
        scored
    }

    pub fn to_bytes(&self) -> Vec<u8> {
        let mut out = Vec::with_capacity(8 + self.data.len() * 4);
        out.extend_from_slice(&(self.dims as u64).to_le_bytes());
        for x in &self.data {
            out.extend_from_slice(&x.to_le_bytes());
        }
        out
    }

    pub fn from_bytes(bytes: &[u8]) -> Option<Self> {
        let (head, rest) = bytes.split_at_checked(8)?;
        let dims = usize::try_from(u64::from_le_bytes(head.try_into().ok()?)).ok()?;
        if dims == 0 || dims > 16_384 || rest.len() % 4 != 0 || (rest.len() / 4) % dims != 0 {
            return None;
        }
        let data = rest
            .chunks_exact(4)
            .map(|c| f32::from_le_bytes([c[0], c[1], c[2], c[3]]))
            .collect();
        Some(Self { dims, data })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cosine_top_k() {
        let mut v = Vectors::new(3);
        assert!(v.push(&[1.0, 0.0, 0.0]));
        assert!(v.push(&[0.0, 2.0, 0.0]));
        assert!(v.push(&[1.0, 1.0, 0.0]));
        assert!(!v.push(&[1.0, 0.0]));
        assert_eq!(v.len(), 3);
        let top = v.top_k(&[0.0, 5.0, 0.1], 2);
        assert_eq!(top[0].0, 1);
        assert_eq!(top[1].0, 2);
        assert!((top[0].1 - 0.9998).abs() < 0.01);
    }

    #[test]
    fn bytes_round_trip_and_rejects_garbage() {
        let mut v = Vectors::new(2);
        v.push(&[3.0, 4.0]);
        let back = Vectors::from_bytes(&v.to_bytes()).unwrap();
        assert_eq!(back, v);
        assert!(Vectors::from_bytes(&[1, 2, 3]).is_none());
        let mut bad = v.to_bytes();
        bad.push(0);
        assert!(Vectors::from_bytes(&bad).is_none());
    }
}
