"""
core/engine.py
Core Kernel & Middleware Pipeline for Projectionist.
Coordinates incoming messages across all chat channels:
1. Identity & Role authorization
2. Universal cancellation ('0')
3. Slash command routing & role gating
4. URL / pattern matchers (Letterboxd film & list links)
5. Expiring multi-turn dialog continuations (WAITING_*)
6. Default natural-language request flow
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

from projectionist.clients.ai import resolve_ai_settings
from projectionist.clients.overseerr import OverseerrService
from projectionist.clients.plex import PlexClient
from projectionist.clients.radarr import RadarrService
from projectionist.clients.sonarr import SonarrService
from projectionist.core.collections import (
    WAITING_LB_COLLECTION,
    CollectionTracker,
    handle_lb_collection_choice,
    handle_media_available_event,
    handle_source_url,
)
from projectionist.core.commands import (
    WAITING_KEEP_CHOICE,
    CommandContext,
    CommandRegistry,
    handle_keep_choice,
    parse_command,
    register_core_commands,
)
from projectionist.core.dialogs import DEFAULT_DIALOG_TTL_SECONDS, DialogStore
from projectionist.core.events import EventBus, MediaAvailable
from projectionist.core.models import (
    ADMIN,
    IncomingMessage,
    OutgoingMessage,
    canonical_id,
    load_users,
    role_of,
    user_ids,
)
from projectionist.core.requests import (
    WAITING_CONFIRM,
    WAITING_SEASON,
    handle_confirm_choice,
    handle_season_choice,
    start_search,
)
from projectionist.db import Database, get_db
from projectionist.sources import Source, build_default_sources

logger = logging.getLogger(__name__)

ReplyFn = Callable[[OutgoingMessage], None]
ContinuationHandler = Callable[["Kernel", str, str, dict[str, Any], ReplyFn], None]
SpawnFn = Callable[..., None]

_WORKER_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="projectionist")


def _safe_invoke(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    try:
        fn(*args, **kwargs)
    except Exception:
        logger.exception("Unhandled error in background worker task '%s'", getattr(fn, "__name__", fn))


def default_spawn(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> None:
    """Submit a background task to the bounded worker pool with structured error logging."""
    _WORKER_POOL.submit(_safe_invoke, fn, *args, **kwargs)


@dataclass(frozen=True)
class ContinuationSpec:
    """Specification for a multi-turn dialog state (`WAITING_*`)."""
    status: str
    valid_choices: Callable[[dict[str, Any]], Iterable[str]]
    handler: ContinuationHandler
    invalid_digit_message: str = "Invalid choice. Please reply with a valid number or 0 to cancel."


class Kernel:
    """Central application kernel shared by channel adapters, webhooks, and plugins."""

    def __init__(
        self,
        config: Optional[dict[str, Any]] = None,
        db: Optional[Database] = None,
        plex: Optional[PlexClient] = None,
        overseerr: Optional[OverseerrService] = None,
        radarr: Optional[RadarrService] = None,
        sonarr: Optional[SonarrService] = None,
        tracker: Optional[CollectionTracker] = None,
        dispatcher: Optional[Any] = None,
        sources: Optional[Iterable[Source]] = None,
        spawn: Optional[SpawnFn] = None,
        dialog_ttl_seconds: int = DEFAULT_DIALOG_TTL_SECONDS,
    ) -> None:
        self.config = config or {}
        self.db = db or get_db()
        self.users = load_users(self.config)
        self.dialogs = DialogStore(db=self.db, ttl_seconds=dialog_ttl_seconds)
        self.events = EventBus()
        self.commands = CommandRegistry()
        self.continuations: dict[str, ContinuationSpec] = {}
        self.status_providers: list[Callable[[], Optional[str]]] = []
        self.protect_hooks: list[Callable[[int], bool]] = []
        self.scheduled_jobs: list[dict[str, Any]] = []
        self.cli_jobs: dict[str, Callable[..., int]] = {}
        self.sources: list[Source] = (
            list(sources) if sources is not None else build_default_sources(self.config)
        )
        self.dispatcher = dispatcher
        self.spawn: SpawnFn = spawn or default_spawn

        try:
            self.ai_model, self.ai_api_key, self.ai_base_url = resolve_ai_settings(self.config)
        except Exception as exc:
            logger.warning("AI environment setup fallback: %s", exc)
            self.ai_model = "gemini/gemini-3.5-flash-lite"
            self.ai_api_key = None
            self.ai_base_url = None

        if plex is not None:
            self.plex: Optional[PlexClient] = plex
        else:
            plex_cfg = self.config.get("plex", {})
            if isinstance(plex_cfg, dict) and plex_cfg.get("url") and plex_cfg.get("token"):
                self.plex = PlexClient.from_config(self.config)
            else:
                self.plex = None

        self.overseerr = overseerr if overseerr is not None else OverseerrService.from_config(self.config)
        self.radarr = radarr if radarr is not None else RadarrService.from_config(self.config)
        self.sonarr = sonarr if sonarr is not None else SonarrService.from_config(self.config)
        self.tracker = tracker if tracker is not None else CollectionTracker(
            plex=self.plex,
            overseerr=self.overseerr,
            db=self.db,
            config=self.config,
        )

        # Wire Core capabilities
        register_core_commands(self.commands)
        self._register_core_continuations()
        self.events.subscribe(MediaAvailable, lambda ev: handle_media_available_event(self, ev))

    def _register_core_continuations(self) -> None:
        self.register_continuation(
            ContinuationSpec(
                status=WAITING_KEEP_CHOICE,
                valid_choices=lambda p: (p.get("options") or {}).keys(),
                handler=handle_keep_choice,
                invalid_digit_message="Invalid choice. Please reply with a valid number or 0 to cancel.",
            )
        )
        self.register_continuation(
            ContinuationSpec(
                status=WAITING_LB_COLLECTION,
                valid_choices=lambda _p: ("1", "2"),
                handler=handle_lb_collection_choice,
                invalid_digit_message=(
                    "Invalid choice. Reply *1* for Collection + Download, *2* for Download only, or *0* to cancel."
                ),
            )
        )
        self.register_continuation(
            ContinuationSpec(
                status=WAITING_CONFIRM,
                valid_choices=lambda p: (p.get("options") or {}).keys(),
                handler=handle_confirm_choice,
                invalid_digit_message="Invalid choice. Please reply with a valid number or 0 to cancel.",
            )
        )
        self.register_continuation(
            ContinuationSpec(
                status=WAITING_SEASON,
                valid_choices=lambda _p: ("1", "2", "3"),
                handler=handle_season_choice,
                invalid_digit_message="Invalid choice. Reply 1, 2, 3, or 0 to cancel.",
            )
        )

    # ------------------------------------------------------------------
    # Plugin & Extension Registration Hooks
    # ------------------------------------------------------------------

    def register_continuation(self, spec: ContinuationSpec) -> None:
        self.continuations[spec.status] = spec

    def register_status_provider(self, fn: Callable[[], Optional[str]]) -> None:
        self.status_providers.append(fn)

    def register_protect_hook(self, fn: Callable[[int], bool]) -> None:
        self.protect_hooks.append(fn)

    def register_source(self, source: Source) -> None:
        self.sources.append(source)

    def register_cli_job(self, name: str, runner: Callable[..., int]) -> None:
        self.cli_jobs[name] = runner

    def run_cli_job(self, name: str, dry_run: Optional[bool] = None) -> int:
        runner = self.cli_jobs.get(name)
        if runner is None:
            known = ", ".join(sorted(self.cli_jobs)) or "none"
            logger.error("Unknown job '%s'. Available jobs: %s", name, known)
            return 2
        res = runner(dry_run=dry_run)
        return int(res) if isinstance(res, int) else 0

    def register_job(
        self,
        name: str,
        func: Callable[[], Any],
        cron: str,
        run_on_startup: bool = False,
    ) -> None:
        self.scheduled_jobs.append({
            "name": name,
            "func": func,
            "cron": cron,
            "run_on_startup": run_on_startup,
        })
        if name not in self.cli_jobs:
            self.cli_jobs[name] = lambda dry_run=None: (func(), 0)[1]

    # ------------------------------------------------------------------
    # Outbound Delivery Helpers
    # ------------------------------------------------------------------

    def send(self, recipient: str, message: OutgoingMessage | str) -> Optional[str]:
        if not self.dispatcher:
            return None
        out = message if isinstance(message, OutgoingMessage) else OutgoingMessage(str(message))
        return self.dispatcher.send(recipient, out)

    def broadcast(
        self,
        message: OutgoingMessage | str,
        recipients: Optional[list[str]] = None,
    ) -> list[str]:
        if not self.dispatcher:
            return []
        targets = recipients if recipients is not None else user_ids(self.users)
        out = message if isinstance(message, OutgoingMessage) else OutgoingMessage(str(message))
        return self.dispatcher.broadcast(out, recipients=targets)

    def alert_admins(self, body: str) -> list[str]:
        if not self.dispatcher:
            return []
        admins = user_ids(self.users, ADMIN)
        return self.dispatcher.broadcast(
            OutgoingMessage(f"🚨 *Projectionist Alert*\n\n{body}"),
            recipients=admins,
        )

    # ------------------------------------------------------------------
    # Inbound Middleware Pipeline
    # ------------------------------------------------------------------

    def _run_command_async(self, sender: str, text: str) -> None:
        ctx = CommandContext(sender=sender, kernel=self)
        try:
            out = self.commands.dispatch(text, ctx)
        except Exception as exc:
            logger.exception("Command execution failed for '%s': %s", text, exc)
            self.send(sender, OutgoingMessage("❌ Something went wrong while running that command."))
            return
        if out is not None:
            self.send(sender, out)

    def handle_message(self, incoming: IncomingMessage, reply: Optional[ReplyFn] = None) -> None:
        """
        Process an incoming message or button tap from any channel adapter.
        `reply` handles immediate synchronous responses (e.g. TwiML on WhatsApp, or direct send on TG/Discord).
        """
        sender = canonical_id(incoming.sender)
        text = (incoming.text or "").strip()
        emit_reply: ReplyFn = reply or (lambda out: self.send(sender, out))  # type: ignore[assignment]

        # 1. Role authorization
        role = role_of(sender, self.users)
        if role is None:
            ch_prefix = sender.split(":", 1)[0] if ":" in sender else "unknown"
            logger.info("Ignored message from unauthorized sender on channel '%s'.", ch_prefix)
            logger.debug("Unauthorized sender ID: %s", incoming.sender)
            return

        if not text:
            return

        # 2. Universal cancellation
        if text == "0":
            self.dialogs.clear(sender)
            emit_reply(OutgoingMessage("❌ Cancelled."))
            return

        # 3. Slash commands
        parsed_cmd = parse_command(text)
        if parsed_cmd is not None:
            cmd_name, _ = parsed_cmd
            spec = self.commands.get(cmd_name)
            admin_required = spec.admin_only if spec is not None else True
            if admin_required and role != ADMIN:
                emit_reply(OutgoingMessage("Commands are for admins. Just tell me what you'd like to watch."))
                return
            self.dialogs.clear(sender)
            self.spawn(self._run_command_async, sender, text)
            return

        # 4. External source URL matchers (Letterboxd, etc.)
        if not incoming.is_button:
            for source in self.sources:
                matched_url = source.match(text)
                if matched_url:
                    self.dialogs.clear(sender)
                    self.spawn(handle_source_url, self, source, matched_url, sender, role == ADMIN)
                    return

        # 5. Active expiring dialog continuation
        dialog = self.dialogs.get(sender)
        if dialog is not None:
            cont = self.continuations.get(dialog.status)
            if cont is not None:
                valid_keys = set(cont.valid_choices(dialog.payload))
                if text in valid_keys:
                    try:
                        cont.handler(self, sender, text, dialog.payload, emit_reply)
                    except Exception as exc:
                        logger.exception("Continuation '%s' failed for %s: %s", dialog.status, sender, exc)
                        self.dialogs.clear(sender)
                        emit_reply(OutgoingMessage("❌ Something went wrong while processing your selection."))
                    return
                if text.isdigit() or incoming.is_button:
                    emit_reply(OutgoingMessage(cont.invalid_digit_message))
                    return
                # Non-digit free text resets stale dialog to IDLE and falls through to search
                self.dialogs.clear(sender)
            else:
                self.dialogs.clear(sender)

        # 6. Default IDLE natural-language media search
        self.spawn(start_search, self, sender, text)
        emit_reply(OutgoingMessage("🔍 Searching..."))
