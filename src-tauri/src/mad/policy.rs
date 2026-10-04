//! Autonomy levels. One decision table for every action MAD can take, so the rules live in
//! one tested place: what runs on its own, what needs the user, what never happens.

use serde::{Deserialize, Serialize};

use super::settings::Autonomy;

#[derive(Clone, Debug, PartialEq, Eq)]
// The table covers the actions of every phase; variants for agents that are not built yet
// (code, media, MCP, A2A) are exercised by the tests and wired as those agents arrive.
#[allow(dead_code)]
pub enum Action {
    /// Reading the project or the knowledge base.
    Read,
    /// Model calls that only produce text.
    GenerateText,
    /// Web search through a provider.
    WebSearch,
    /// Writing inside MAD's own artifacts folder.
    WriteArtifact,
    /// Image or video generation that costs money.
    GenerateMedia,
    /// Editing files inside MAD's isolated worktree.
    EditWorktree,
    /// A command from the project's allow list.
    RunAllowedCommand,
    /// Any other command.
    RunCommand,
    /// Tool of an MCP server; `read_only` from its annotations (absent means write).
    McpTool { read_only: bool },
    /// Calling a remote A2A agent.
    RemoteAgent { spends_money: bool },
    /// Applying MAD's changes to the user's project.
    ApplyChanges,
    DeleteFile,
    /// Never allowed: push, deploy, publish, pay, send email.
    Forbidden,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum Decision {
    Allow,
    Ask,
    Deny,
}

/// `allow_listed` is true when the user put this exact action on the Autonomous allow list.
pub fn decide(level: Autonomy, action: &Action, allow_listed: bool) -> Decision {
    use Action::*;
    match (level, action) {
        (_, Forbidden) => Decision::Deny,
        (Autonomy::Advisor, _) => Decision::Deny,
        (_, Read | GenerateText | WriteArtifact | EditWorktree | RunAllowedCommand) => Decision::Allow,
        (_, McpTool { read_only: true }) => Decision::Allow,
        (_, RemoteAgent { spends_money: false }) => Decision::Allow,
        (_, WebSearch) => Decision::Allow,
        // Never automatic, whatever the allow list says.
        (_, DeleteFile | ApplyChanges) => Decision::Ask,
        (Autonomy::Autonomous, _) if allow_listed => Decision::Allow,
        _ => Decision::Ask,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use Action::*;

    #[test]
    fn advisor_never_executes() {
        for a in [Read, GenerateText, WriteArtifact, RunAllowedCommand] {
            assert_eq!(decide(Autonomy::Advisor, &a, true), Decision::Deny);
        }
    }

    #[test]
    fn assistant_defaults() {
        let l = Autonomy::Assistant;
        assert_eq!(decide(l, &Read, false), Decision::Allow);
        assert_eq!(decide(l, &WriteArtifact, false), Decision::Allow);
        assert_eq!(decide(l, &RunAllowedCommand, false), Decision::Allow);
        assert_eq!(decide(l, &RunCommand, true), Decision::Ask);
        assert_eq!(decide(l, &McpTool { read_only: false }, true), Decision::Ask);
        assert_eq!(decide(l, &McpTool { read_only: true }, false), Decision::Allow);
        assert_eq!(decide(l, &RemoteAgent { spends_money: true }, false), Decision::Ask);
        assert_eq!(decide(l, &GenerateMedia, false), Decision::Ask);
        assert_eq!(decide(l, &ApplyChanges, false), Decision::Ask);
    }

    #[test]
    fn autonomous_only_with_allow_list_and_never_for_dangerous_actions() {
        let l = Autonomy::Autonomous;
        assert_eq!(decide(l, &RunCommand, true), Decision::Allow);
        assert_eq!(decide(l, &RunCommand, false), Decision::Ask);
        assert_eq!(decide(l, &DeleteFile, true), Decision::Ask);
        assert_eq!(decide(l, &ApplyChanges, true), Decision::Ask);
        assert_eq!(decide(l, &Forbidden, true), Decision::Deny);
    }
}
