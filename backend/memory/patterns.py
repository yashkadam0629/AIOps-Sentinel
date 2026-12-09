"""Error-pattern comparison shared by the retriever and incident memory."""

from __future__ import annotations


def _norm(template: str) -> str:
    return " ".join(template.lower().split())[:160]


def compare_patterns(current: list[str], past: list[str]) -> tuple[list[str], list[str]]:
    """Return (shared, differing): current templates also seen in the past incident, and those that were not."""
    past_norm = {_norm(p) for p in past}
    shared = [c for c in current if _norm(c) in past_norm]
    differing = [c for c in current if _norm(c) not in past_norm]
    return shared, differing
