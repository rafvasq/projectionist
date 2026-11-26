"""Optional plugins for Projectionist's Microkernel."""

from projectionist.plugins.base import Plugin
from projectionist.plugins.cleaner import CleanerPlugin, run_cleaner
from projectionist.plugins.curator import CuratorPlugin, run_curator
from projectionist.plugins.digest import DigestPlugin, run_digest

BUILTIN_PLUGINS: tuple[Plugin, ...] = (
    CleanerPlugin(),
    CuratorPlugin(),
    DigestPlugin(),
)

__all__ = [
    "BUILTIN_PLUGINS",
    "CleanerPlugin",
    "CuratorPlugin",
    "DigestPlugin",
    "Plugin",
    "run_cleaner",
    "run_curator",
    "run_digest",
]
