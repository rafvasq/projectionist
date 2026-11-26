"""
plugins/base.py
Microkernel Plugin protocol for optional Projectionist extensions.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel


class Plugin(Protocol):
    """Protocol implemented by optional plugins (cleaner, curator, digest, ...)."""

    name: str

    def is_enabled(self, cfg: dict[str, Any]) -> bool: ...

    def setup(self, kernel: Kernel) -> None: ...

    # Optional hook registering on-demand CLI `run-job <name>` handlers regardless of `enabled`:
    # def register_cli(self, kernel: Kernel) -> None: ...
