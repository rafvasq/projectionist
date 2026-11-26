"""Deterministic offline scripted AI session helper for unit tests."""

from __future__ import annotations

from projectionist.clients.ai import AISession


class ScriptedBackend:
    """Returns pre-scripted string responses in order and counts calls."""

    def __init__(self, responses: tuple[str, ...]) -> None:
        self.responses = responses
        self.idx = 0
        self.calls: list[list[dict[str, str]]] = []

    def __call__(self, messages: list[dict[str, str]]) -> str:
        self.calls.append(list(messages))
        if self.idx >= len(self.responses):
            raise IndexError(f"ScriptedBackend ran out of answers after {self.idx} call(s)")
        ans = self.responses[self.idx]
        self.idx += 1
        return ans


def scripted_session(*responses: str) -> tuple[AISession, ScriptedBackend]:
    backend = ScriptedBackend(responses)
    return AISession(model="gemini/test", complete_fn=backend), backend
