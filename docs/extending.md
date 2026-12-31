# Extending Projectionist

Core commands, chat channels, external sources, and scheduled plugins all plug into the `Kernel` through small Python protocols without touching the rest of the codebase.

::: tip Local dev setup
See [`CONTRIBUTING.md`](https://github.com/rafvasq/projectionist/blob/main/CONTRIBUTING.md) and [`AGENTS.md`](https://github.com/rafvasq/projectionist/blob/main/AGENTS.md) in the repository for full local virtual-environment setup, test runner instructions, AI contributor guidelines, and how to build this VitePress docs site locally. For a visual reference of how adapters and plugins connect to the core, check [`assets/architecture.svg`](https://github.com/rafvasq/projectionist/blob/main/assets/architecture.svg) or the [Architecture](/architecture) page.
:::

## Adding a slash command

Register a `CommandSpec` in `projectionist/core/commands.py` for always-on core commands, or inside a plugin's `setup(kernel)` method for plugin-specific commands:

```python
from projectionist.core.commands import CommandContext, CommandSpec
from projectionist.core.models import OutgoingMessage

def cmd_ping(ctx: CommandContext, arg: str) -> OutgoingMessage:
    return OutgoingMessage("Pong.")

kernel.commands.register(
    CommandSpec(
        name="ping",
        usage="/ping",
        summary="Check if the bot is awake.",
        handler=cmd_ping,
        admin_only=True,
    )
)
```

Active commands show up automatically in `/help` and sync to Telegram's `/` menu on startup.

## Adding a plugin

Create a package under `projectionist/plugins/<name>/` implementing the `Plugin` protocol (`name`, `is_enabled(cfg)`, and `setup(kernel)`), then add an instance to `BUILTIN_PLUGINS` in `projectionist/plugins/__init__.py`:

```python
from typing import Any
from projectionist.core.engine import Kernel

class ExamplePlugin:
    name = "example"

    def is_enabled(self, cfg: dict[str, Any]) -> bool:
        return bool((cfg.get("plugins") or {}).get("example", {}).get("enabled", False))

    def setup(self, kernel: Kernel) -> None:
        cron = str(kernel.config["plugins"]["example"].get("cron") or "0 9 * * 1")
        kernel.register_job("example", lambda: run_example(kernel), cron=cron)
        kernel.register_status_provider(lambda: "Example: active")
```

Available extension hooks on `Kernel` and `Database`:

- **`kernel.commands.register(spec)`**: Adds a slash command only when the plugin is enabled.
- **`kernel.register_job(name, func, cron, run_on_startup=False)`**: Schedules an in-process `APScheduler` job and exposes it automatically to `python -m projectionist run-job <name>`.
- **`kernel.register_cli_job(name, runner)`**: Registers a custom CLI runner (with optional `dry_run` flag handling and exit code) even when the plugin is disabled in `config.yaml`.
- **`kernel.register_status_provider(fn)`**: Appends a live status line to `/status`.
- **`kernel.register_protect_hook(fn)`**: Runs `fn(rating_key)` whenever an item is protected via `/keep` or a collection import (for example to rescue it from a plugin queue).
- **`kernel.register_source(source)`**: Registers an external link or list resolver.
- **`kernel.register_continuation(spec)`**: Registers a custom multi-turn `WAITING_*` dialog state.
- **`kernel.db.ensure_plugin_schema(name, fn)`**: Creates and migrates plugin-owned SQLite tables outside core `projectionist/db.py`.

## Adding a source

Implement the `Source` protocol (`name`, `label`, `match`, `resolve`, and optional `from_config(cfg)`) under `projectionist/sources/<name>.py` and add the class to `BUILTIN_SOURCE_CLASSES` in `projectionist/sources/__init__.py` (or register an instance dynamically with `kernel.register_source(...)`):

```python
from typing import Optional
from projectionist.sources.base import ListPermissionError, ResolvedSource, SourceItem, SourceList

class ImdbSource:
    name = "imdb"
    label = "IMDb"

    @classmethod
    def from_config(cls, cfg: dict) -> "ImdbSource":
        return cls()

    def match(self, text: str) -> Optional[str]:
        return text if text.startswith("https://www.imdb.com/") else None

    def resolve(self, url: str, allow_lists: bool = True) -> Optional[ResolvedSource]:
        if "/list/" in url:
            if not allow_lists:
                raise ListPermissionError("Admin required for list imports.")
            return SourceList(
                title="Top Noir",
                items=[SourceItem(title="Heat", year=1995, media_type="movie")],
                allow_tv=True,
            )
        # If tmdb_id is None, Core resolves title + year automatically via Overseerr
        return SourceItem(title="Heat", year=1995, media_type="movie")
```

`CollectionTracker` handles confirmation prompts, pre-resolved `tmdb_id` fast-paths, mixed movie and TV show collections (`allow_tv=True`), shared `media_requests` timestamps, and arrival updates automatically for any `SourceList`.

## Adding a chat channel

Implement the `Channel` protocol (`name`, `is_configured`, `send`, `start`, `stop`, and optional `create_blueprint(kernel, testing_getter)` for HTTP webhook channels) in `projectionist/channels/<name>.py` and include it in `build_kernel()` in `projectionist/app.py`:

```python
from typing import Optional
from projectionist.core.engine import Kernel
from projectionist.core.models import OutgoingMessage

class CustomChannel:
    name = "custom"

    @property
    def is_configured(self) -> bool:
        return True

    def send(self, address: str, message: OutgoingMessage) -> Optional[str]:
        # Deliver message.text and render message.choices as buttons or numbered lines
        return "msg-id"

    def start(self, kernel: Kernel) -> None:
        # Start background polling or gateway listener if needed
        pass

    def stop(self) -> None:
        pass
```

Inbound messages only need to call `kernel.handle_message(IncomingMessage(sender="custom:<id>", text=..., is_button=...))`. Render `OutgoingMessage.choices` as native buttons when the platform supports them, or pass the message through `format_numbered_choices()` for plain-text channels.

## Testing extensions

Run the offline suite from the repository root:

```bash
python -m pytest tests/ -v
```

Every test in `tests/` automatically gets a fresh temporary SQLite database and `tests/conftest.py` blocks unmocked mutating HTTP requests (`POST`, `PUT`, `PATCH`, `DELETE`) and live Discord gateway connections so tests cannot modify external services by mistake.
