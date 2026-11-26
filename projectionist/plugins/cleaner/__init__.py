"""
plugins/cleaner/__init__.py
Optional Cleaner Plugin registration for Projectionist's Microkernel.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Optional

from projectionist.core.commands import CommandSpec
from projectionist.plugins.cleaner.commands import cleaner_status_line, cmd_leaving, cmd_log
from projectionist.plugins.cleaner.queue import dequeue, ensure_cleaner_schema
from projectionist.plugins.cleaner.retention import cleaner_config
from projectionist.plugins.cleaner.runner import run_cleaner

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

DEFAULT_CLEANER_CRON = "0 4 * * 4"


class CleanerPlugin:
    name = "cleaner"

    def is_enabled(self, cfg: dict[str, Any]) -> bool:
        return bool(cleaner_config(cfg).get("enabled", False))

    def register_cli(self, kernel: Kernel) -> None:
        def _cli(dry_run: Optional[bool] = None) -> int:
            res = run_cleaner(kernel=kernel, dry_run=dry_run)
            if (
                res.get("status") in ("plex_error", "radarr_not_configured", "sonarr_not_configured", "config_error")
                or res.get("failed")
            ):
                return 1
            return 0

        kernel.register_cli_job("cleaner", _cli)

    def setup(self, kernel: Kernel) -> None:
        kernel.db.ensure_plugin_schema("cleaner", ensure_cleaner_schema)
        del_cfg = cleaner_config(kernel.config)
        cron = str(del_cfg.get("cron") or DEFAULT_CLEANER_CRON)

        kernel.commands.register(
            CommandSpec("leaving", "/leaving", "movies flagged for deletion", cmd_leaving)
        )
        kernel.commands.register(
            CommandSpec("log", "/log", "the cleaner's last few runs", cmd_log)
        )
        kernel.register_status_provider(lambda: cleaner_status_line(kernel.db))
        kernel.register_protect_hook(lambda rating_key: dequeue(rating_key, kernel.db))
        kernel.register_job(
            name="cleaner",
            func=lambda: run_cleaner(kernel=kernel),
            cron=cron,
            run_on_startup=bool(del_cfg.get("run_on_startup", False)),
        )


__all__ = ["CleanerPlugin", "run_cleaner"]
