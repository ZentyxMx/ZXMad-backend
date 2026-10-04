//! Anti-exfiltration seal. Once a turn touches something sensitive (a blocked path, a path
//! outside the project; later also a command outside the allow list), it loses every
//! network-capable tool for the rest of the turn: web search, semantic search calls, and
//! later remote MCP and A2A.

use serde::Serialize;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "camelCase")]
pub enum Taint {
    SensitivePath,
    OutsideProject,
}

#[derive(Clone, Debug, Default)]
pub struct Seal {
    taints: Vec<Taint>,
}

impl Seal {
    pub fn new() -> Self {
        Self::default()
    }

    pub fn taint(&mut self, t: Taint) {
        if !self.taints.contains(&t) {
            log::info!("seal tainted: {t:?}");
            self.taints.push(t);
        }
    }

    pub fn network_allowed(&self) -> bool {
        self.taints.is_empty()
    }

    pub fn taints(&self) -> &[Taint] {
        &self.taints
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn taint_closes_network() {
        let mut s = Seal::new();
        assert!(s.network_allowed());
        s.taint(Taint::SensitivePath);
        s.taint(Taint::SensitivePath);
        assert!(!s.network_allowed());
        assert_eq!(s.taints().len(), 1);
    }
}
