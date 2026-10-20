"""MAD's Brain, the heart of the Control Plane:

guard → plan (validated DAG) → estimate → policy → specialists in parallel (agents.py) → cited
synthesis → guard → verification (with a correction round) → audit.

Every decision that matters goes through the Policy Engine, the budget and the audit chain;
approvals are durable, expire and are bound to the hash of their action.

One class, in parts:

- `base.py`: the runs' state and the ports every part uses (events, audit, accounting, models,
  Safety Guard helpers) and the **Action Gate**, the one door for every side effect.
- `goals.py`: commands, queries and the documents pipeline (plan → DAG → tasks).
- `tools.py`: the agents' tools (knowledge base, memory, questions, media, A2A, MCP).
- `code_flow.py`: code tasks on a repository.
- `chat.py`: the general chat mode.
- `answer.py`: synthesis, verification, correction and memory.
"""

from .answer import Answer
from .base import Blocked, GoalError, Run
from .chat import Chat
from .code_flow import CodeFlow
from .goals import Goals
from .projects import Projects
from .tools import Tools


class Brain(Goals, Chat, Tools, CodeFlow, Projects, Answer):
    pass


__all__ = ["Blocked", "Brain", "GoalError", "Run"]
