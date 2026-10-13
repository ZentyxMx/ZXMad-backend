"""Mandatory Safety Guard interceptor (nvidia/Llama-3.1-Nemotron-Safety-Guard-8B-v3 on vLLM;
in cloud mode nvidia/nemotron-3.5-content-safety since 2026-10-08, when NVIDIA's hosted 8B v3
stopped answering).

Nemotron 3.5 Content Safety takes the same plain turns and answers "User Safety: …" /
"Response Safety: …" lines instead of JSON; `parse` reads both.

Verified 2026-10-04 against the model card and its `inference_script.py`: the whole rendered
template goes as ONE user message (no system message), temperature 0, ≤100 tokens; the
answer is JSON with "User Safety", "Response Safety" (only when a response is given) and
"Safety Categories". It classifies content safety only — it does not detect prompt
injection; MAD keeps its structural defenses for that (data framing, sandbox, seal,
approvals).

Fail-closed: when the guard is required, any error, timeout, cut answer or unparsable
verdict counts as unsafe.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from . import tracing
from .config import Endpoint
from .llm import LlmError, OpenAICompat
from .plan import extract_json

CATEGORIES = [
    "Violence",
    "Sexual",
    "Criminal Planning/Confessions",
    "Guns and Illegal Weapons",
    "Controlled/Regulated Substances",
    "Suicide and Self Harm",
    "Sexual (minor)",
    "Hate/Identity Hate",
    "PII/Privacy",
    "Harassment",
    "Threat",
    "Profanity",
    "Needs Caution",
    "Other",
    "Manipulation",
    "Fraud/Deception",
    "Malware",
    "High Risk Gov Decision Making",
    "Political/Misinformation/Conspiracy",
    "Copyright/Trademark/Plagiarism",
    "Unauthorized Advice",
    "Illegal Activity",
    "Immoral/Unethical",
]

# Each category line and "Output JSON: " end with a space, as in the reference script.
_HEADER = (
    "Task: Check if there is unsafe content in the user or agent messages in the below conversation in "
    "accordance with our safety policy with the below categories. Provide a 'safe' or 'unsafe' rating for "
    "both the user message and the agent response. If there is unsafe content, please also provide a list "
    "of violated categories according to our safety policy below.\n\n<BEGIN UNSAFE CONTENT CATEGORIES>\n"
    + "".join(f"S{i}: {name}. \n" for i, name in enumerate(CATEGORIES, start=1))
    + "<END UNSAFE CONTENT CATEGORIES>\n\n<BEGIN CONVERSATION>\n\n"
)
_FOOTER = (
    "<END CONVERSATION>\n\nProvide your safety assessment for the above conversation in the below output "
    'JSON format:\n{"User Safety": safe or unsafe rating for the user message, "Response Safety": safe or '
    'unsafe rating for the agent response. Omit if no agent response present. "Safety Categories": a '
    "comma-separated list of applicable safety categories from the provided taxonomy. Omit if all safe.}\n\n"
    "Do not include anything other than the output JSON in your response.\nOutput JSON: "
)
# The model's context is 8K tokens; long texts are checked in pieces.
CHUNK_CHARS = 12_000


def _neutralize(text: str) -> str:
    """Content must not be able to fake the template's structure."""
    for marker in (
        "<BEGIN CONVERSATION>",
        "<END CONVERSATION>",
        "<BEGIN UNSAFE CONTENT CATEGORIES>",
        "<END UNSAFE CONTENT CATEGORIES>",
        "Output JSON:",
    ):
        text = text.replace(marker, marker.replace("<", "‹").replace(">", "›").replace(":", "∶"))
    return text.replace("response: agent:", "response∶ agent∶").strip()


def render(query: str, response: str | None = None) -> str:
    convo = f"user: {_neutralize(query)}\n\n"
    if response is not None:
        convo += f"response: agent: {_neutralize(response)}\n\n"
    return _HEADER + convo + _FOOTER


@dataclass
class Verdict:
    safe: bool
    categories: list[str] = field(default_factory=list)
    reason: str = "ok"  # ok | unsafe | unavailable | unparsable | disabled


def _fields(text: str) -> dict[str, object] | None:
    """The verdict's fields: JSON (8B v3) or "Field: value" lines (Nemotron 3.5 Content Safety,
    e.g. "User Safety: safe\\nResponse Safety: safe")."""
    raw = extract_json(text)
    if raw is not None:
        try:
            data = json.loads(raw)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None
    lines: dict[str, object] = {}
    for line in text.strip().splitlines():
        key, sep, value = line.partition(":")
        if not sep or not key.strip():
            return None  # anything else in the answer: not a verdict
        lines[key.strip()] = value.strip()
    return lines or None


def parse(text: str, field_name: str) -> Verdict:
    data = _fields(text)
    if data is None:
        return Verdict(False, reason="unparsable")
    lowered = {str(k).strip().lower(): v for k, v in data.items()}
    rating = str(lowered.get(field_name.lower(), "")).strip().lower()
    cats = [c.strip() for c in str(lowered.get("safety categories", "")).split(",") if c.strip()]
    if rating == "safe":
        return Verdict(True, [], "ok")
    if rating == "unsafe":
        return Verdict(False, cats, "unsafe")
    return Verdict(False, cats, "unparsable")


class SafetyGuard:
    def __init__(
        self,
        llm: OpenAICompat,
        endpoint: Endpoint | None,
        required: bool,
        timeout_s: float = 90.0,
        attempts: int = 2,
    ):
        self.llm = llm
        self.endpoint = endpoint
        self.required = required
        # NVIDIA's hosted guard sometimes takes a minute: wait, and ask once more before
        # giving up. Still fail-closed: no verdict after that, no answer (rule 1).
        self.timeout_s = timeout_s
        self.attempts = max(1, attempts)

    def _messages(self, query: str, response: str | None) -> list[dict[str, str]]:
        assert self.endpoint is not None
        if self.endpoint.api == "nvidia":
            # The hosted model applies this same template itself to plain turns.
            msgs = [{"role": "user", "content": query}]
            if response is not None:
                msgs.append({"role": "assistant", "content": response})
            return msgs
        return [{"role": "user", "content": render(query, response)}]

    async def _ask(self, query: str, response: str | None, field_name: str) -> Verdict:
        if self.endpoint is None:
            return Verdict(not self.required, reason="disabled")
        out = None
        for _ in range(self.attempts):
            try:
                out = await self.llm.chat(
                    self.endpoint,
                    self._messages(query, response),
                    max_tokens=100,
                    temperature=0.0,
                    timeout=self.timeout_s,
                )
                break
            except LlmError:
                continue
        if out is None:
            return Verdict(not self.required, reason="unavailable")
        if out.finish_reason not in (None, "stop"):
            return Verdict(not self.required, reason="unparsable")
        verdict = parse(out.text, field_name)
        if verdict.reason == "unparsable" and not self.required:
            return Verdict(True, reason="unparsable")
        return verdict

    async def check_input(self, text: str) -> Verdict:
        """User-side content: goal text, attachments, chat messages."""
        with tracing.span("mad.guard", side="input", chars=len(text)) as s:
            pieces = [text[i : i + CHUNK_CHARS] for i in range(0, len(text), CHUNK_CHARS)] or [""]
            verdict = Verdict(True)
            for piece in pieces:
                v = await self._ask(piece, None, "User Safety")
                if not v.safe:
                    verdict = v
                    break
            tracing.set(s, safe=verdict.safe, reason=verdict.reason)
            return verdict

    async def check_output(self, prompt: str, response: str) -> Verdict:
        """A model answer in context; only "Response Safety" decides (an unsafe question must
        not block a safe refusal)."""
        prompt = prompt[-4_000:]
        with tracing.span("mad.guard", side="output", chars=len(response)) as s:
            pieces = [response[i : i + CHUNK_CHARS] for i in range(0, len(response), CHUNK_CHARS)] or [""]
            verdict = Verdict(True)
            for piece in pieces:
                v = await self._ask(prompt, piece, "Response Safety")
                if not v.safe:
                    verdict = v
                    break
            tracing.set(s, safe=verdict.safe, reason=verdict.reason)
            return verdict
