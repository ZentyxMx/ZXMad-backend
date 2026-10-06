//! MAD: the multi-agent RAG brain inside MADI.
//!
//! A goal becomes a validated task graph (`plan`); specialist agents (`agents`) run in
//! parallel, retrieving evidence from the knowledge base (`rag`) into a shared evidence bank
//! (`evidence`); MAD synthesizes a cited answer and verifies it against that evidence
//! (`brain`). Budgets, autonomy levels, approvals, audit and history surround the run.

pub mod agents;
mod approvals;
pub mod artifacts;
mod audit;
pub mod brain;
mod budget;
pub mod commands;
pub mod events;
pub mod evidence;
pub mod goal;
pub mod plan;
mod policy;
mod prompts;
pub mod rag;
pub mod remote;
mod settings;
mod store;

pub use settings::{MadSettings, ServerSettings};
