"""
plugins/digest/__init__.py
Optional Weekly Digest Plugin for Projectionist.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Optional

from projectionist.plugins.digest.runner import digest_config, run_digest

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

DEFAULT_DIGEST_CRON = "0 12 * * 5"


class DigestPlugin:
    name = "digest"

    def is_enabled(self, cfg: dict[str, Any]) -> bool:
        return bool(digest_config(cfg).get("enabled", False))

    def register_cli(self, kernel: Kernel) -> None:
        def _cli(dry_run: Optional[bool] = None) -> int:
            run_digest(kernel=kernel)
            return 0

        kernel.register_cli_job("digest", _cli)

    def setup(self, kernel: Kernel) -> None:
        dg_cfg = digest_config(kernel.config)
        cron = str(dg_cfg.get("cron") or DEFAULT_DIGEST_CRON)
        run_startup = bool(dg_cfg.get("run_on_startup", False)) or os.environ.get("FORCE_DIGEST") == "1"
        kernel.register_job(
            name="digest",
            func=lambda: run_digest(kernel=kernel),
            cron=cron,
            run_on_startup=run_startup,
        )


__all__ = ["DigestPlugin", "run_digest"]
