"""
plugins/curator/__init__.py
Optional Curator (AI Themed Rows) Plugin for Projectionist.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from projectionist.plugins.curator.runner import curator_config, ensure_curator_schema, run_curator

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

DEFAULT_CURATOR_CRON = "0 3 * * 1"


class CuratorPlugin:
    name = "curator"

    def is_enabled(self, cfg: dict[str, Any]) -> bool:
        return bool(curator_config(cfg).get("enabled", False))

    def register_cli(self, kernel: Kernel) -> None:
        def _cli(dry_run: Optional[bool] = None) -> int:
            res = run_curator(kernel=kernel)
            return 1 if res.get("status") in ("plex_error", "ai_error") else 0

        kernel.register_cli_job("curator", _cli)

    def setup(self, kernel: Kernel) -> None:
        kernel.db.ensure_plugin_schema("curator", ensure_curator_schema)
        cur_cfg = curator_config(kernel.config)
        cron = str(cur_cfg.get("cron") or DEFAULT_CURATOR_CRON)
        kernel.register_job(
            name="curator",
            func=lambda: run_curator(kernel=kernel),
            cron=cron,
            run_on_startup=bool(cur_cfg.get("run_on_startup", False)),
        )


__all__ = ["CuratorPlugin", "run_curator"]
