"""
app.py
Single Composition Root & Daemon Entrypoint for Projectionist.
Unifies:
- SQLite WAL database (`db.py`)
- Concrete media & AI clients (`clients/`)
- Always-on Chat Core (`core.engine.Kernel`)
- Hexagonal Channel Adapters (`WhatsAppChannel`, `TelegramChannel`, `DiscordChannel`)
- Optional Plugins (`CleanerPlugin`, `CuratorPlugin`, `DigestPlugin`)
- In-process `APScheduler` cron scheduler + Flask webhook server (`/overseerr`, `/whatsapp`, `/health`)

Usage:
  python -m projectionist [--config PATH] [--host HOST] [--port PORT] [--skip-startup-jobs]
  python -m projectionist run-job <job_name> [--config PATH] [--dry-run|--no-dry-run]
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import threading
from typing import Any, Iterable, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from flask import Flask, Response, jsonify, request
from waitress.server import create_server

from projectionist import __version__
from projectionist.channels import (
    Channel,
    DiscordChannel,
    OutboundDispatcher,
    TelegramChannel,
    WhatsAppChannel,
)
from projectionist.clients.overseerr import OverseerrService, validate_overseerr_secret
from projectionist.clients.plex import PlexClient
from projectionist.clients.radarr import RadarrService
from projectionist.clients.sonarr import SonarrService
from projectionist.config import load_config, validate_config
from projectionist.core.collections import CollectionTracker
from projectionist.core.engine import Kernel, SpawnFn
from projectionist.core.events import MediaAvailable
from projectionist.db import Database, get_db, set_db
from projectionist.plugins import BUILTIN_PLUGINS, Plugin
from projectionist.sources import Source

logger = logging.getLogger(__name__)

DEFAULT_COLLECTION_SYNC_CRON = "0 */6 * * *"
MAX_WEBHOOK_BYTES = 1 * 1024 * 1024
PROXY_FORWARDING_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "Forwarded", "CF-Connecting-IP")


def _is_proxied_request(headers: Any) -> bool:
    """Return True when HTTP headers indicate the request traversed an external proxy or tunnel."""
    return any(headers.get(name) for name in PROXY_FORWARDING_HEADERS)


def build_kernel(
    config: Optional[dict[str, Any]] = None,
    db: Optional[Database] = None,
    plex: Optional[PlexClient] = None,
    overseerr: Optional[OverseerrService] = None,
    radarr: Optional[RadarrService] = None,
    sonarr: Optional[SonarrService] = None,
    tracker: Optional[CollectionTracker] = None,
    dispatcher: Optional[OutboundDispatcher] = None,
    channels: Optional[Iterable[Channel]] = None,
    sources: Optional[Iterable[Source]] = None,
    plugins: Optional[Iterable[Plugin]] = None,
    spawn: Optional[SpawnFn] = None,
) -> Kernel:
    """Assemble the complete Projectionist Kernel, channels, sources, and enabled plugins."""
    cfg = config if config is not None else load_config()
    resolved_db = db or get_db()

    if dispatcher is None:
        ch_list = list(channels) if channels is not None else [
            WhatsAppChannel.from_config(cfg),
            TelegramChannel.from_config(cfg),
            DiscordChannel.from_config(cfg),
        ]
        dispatcher = OutboundDispatcher(ch_list)

    kernel = Kernel(
        config=cfg,
        db=resolved_db,
        plex=plex,
        overseerr=overseerr,
        radarr=radarr,
        sonarr=sonarr,
        tracker=tracker,
        dispatcher=dispatcher,
        sources=sources,
        spawn=spawn,
    )

    # Core housekeeping: periodic reconciliation of pending collections
    sync_cron = str((cfg.get("collections") or {}).get("sync_cron") or DEFAULT_COLLECTION_SYNC_CRON)

    def _sync_collections(dry_run: Optional[bool] = None) -> int:
        if kernel.tracker and kernel.plex:
            kernel.tracker.sync_tracked_collections(plex=kernel.plex)
        return 0

    kernel.register_cli_job("collections_sync", _sync_collections)
    if kernel.plex is not None and kernel.tracker is not None:
        kernel.register_job(
            name="collections_sync",
            func=lambda: kernel.tracker.sync_tracked_collections(plex=kernel.plex),  # type: ignore[union-attr]
            cron=sync_cron,
            run_on_startup=True,
        )

    # Register CLI job hooks and activate enabled optional plugins
    for plugin in (plugins if plugins is not None else BUILTIN_PLUGINS):
        cli_hook = getattr(plugin, "register_cli", None)
        if callable(cli_hook):
            cli_hook(kernel)
        if plugin.is_enabled(cfg):
            logger.info("Activating plugin: %s", plugin.name)
            plugin.setup(kernel)

    return kernel


def create_app(
    config: Optional[dict[str, Any]] = None,
    kernel: Optional[Kernel] = None,
    whatsapp_channel: Optional[WhatsAppChannel] = None,
    testing: bool = False,
) -> Flask:
    """Create the Flask application exposing `/health`, `/overseerr`, and `/whatsapp`."""
    app = Flask(__name__)
    app.config["TESTING"] = testing
    app.config["MAX_CONTENT_LENGTH"] = MAX_WEBHOOK_BYTES

    @app.before_request
    def _reject_oversized_payload() -> Optional[Response]:
        if request.content_length and request.content_length > MAX_WEBHOOK_BYTES:
            return Response("Payload Too Large", status=413)
        return None

    cfg = config if config is not None else (kernel.config if kernel is not None else load_config())
    if kernel is None:
        kernel = build_kernel(config=cfg)

    app.extensions["kernel"] = kernel
    app.kernel = kernel  # type: ignore[attr-defined]

    os_secret = (cfg.get("overseerr") or {}).get("webhook_secret") or None
    if not testing and not os_secret:
        logger.warning("overseerr.webhook_secret is not set: the /overseerr webhook will reject requests.")

    testing_getter = lambda: app.config.get("TESTING", False)
    mounted_channels: set[str] = set()
    if whatsapp_channel is not None:
        bp = whatsapp_channel.create_blueprint(kernel, testing_getter=testing_getter)
        if bp is not None:
            app.register_blueprint(bp)
            mounted_channels.add(whatsapp_channel.name)

    if kernel.dispatcher is not None:
        for ch in kernel.dispatcher.all_channels():
            if ch.name in mounted_channels:
                continue
            bp_factory = getattr(ch, "create_blueprint", None)
            if callable(bp_factory):
                bp = bp_factory(kernel, testing_getter=testing_getter)
                if bp is not None:
                    app.register_blueprint(bp)
                    mounted_channels.add(ch.name)

    if "whatsapp" not in mounted_channels:
        fallback_wa = WhatsAppChannel.from_config(cfg)
        app.register_blueprint(fallback_wa.create_blueprint(kernel, testing_getter=testing_getter))

    @app.route("/overseerr", methods=["POST"])
    @app.route("/webhook/overseerr", methods=["POST"])
    def receive_overseerr() -> tuple[str, int] | Response:
        if not app.config.get("TESTING", False):
            if _is_proxied_request(request.headers):
                logger.warning("Rejected proxied request to /overseerr.")
                return Response("Forbidden: Overseerr webhook must be called directly", status=403)
            if not validate_overseerr_secret(request.headers.get("Authorization"), os_secret):
                return Response("Forbidden: Invalid webhook credentials", status=403)

        raw_json = request.get_json(silent=True)
        data = raw_json if isinstance(raw_json, dict) else {}
        logger.info("Received Overseerr Webhook: %s", data.get("notification_type") or "unknown")
        notification_type = data.get("notification_type")

        if notification_type in ("MEDIA_AVAILABLE", "TEST_NOTIFICATION", "TEST"):
            subject = data.get("subject")
            media = data.get("media") or {}
            raw_tmdb = media.get("tmdbId") or data.get("tmdbId")
            tmdb_id: Optional[int] = None
            if raw_tmdb is not None:
                try:
                    tmdb_id = int(raw_tmdb)
                except (ValueError, TypeError):
                    tmdb_id = None

            if notification_type in ("TEST_NOTIFICATION", "TEST"):
                msg = "👋 This is a test notification from Overseerr!"
                title_for_var = "Test Notification"
                is_test = True
            else:
                is_test = False
                if subject:
                    msg = f"🍿 *{subject}* is now available to watch on Plex!"
                    title_for_var = str(subject)
                else:
                    title = media.get("title", "A movie")
                    year_str = f" ({media.get('year')})" if media.get("year") else ""
                    msg = f"🍿 *{title}*{year_str} is now available to watch on Plex!"
                    title_for_var = f"{title}{year_str}"

            kernel.events.emit(
                MediaAvailable(
                    tmdb_id=tmdb_id,
                    title_for_var=title_for_var,
                    message_text=msg,
                    title_hint=media.get("title") or subject,
                    is_test=is_test,
                )
            )

        return "OK", 200

    @app.route("/health", methods=["GET"])
    def health_check() -> tuple[Response, int]:
        return jsonify({"status": "ok"}), 200

    return app


def create_scheduler(kernel: Kernel) -> BackgroundScheduler:
    """Create an in-process APScheduler configured with all Kernel and Plugin cron jobs."""
    tz = os.environ.get("TZ") or None
    scheduler = BackgroundScheduler(timezone=tz) if tz else BackgroundScheduler()
    for job in kernel.scheduled_jobs:
        try:
            trigger = CronTrigger.from_crontab(job["cron"])
        except ValueError as exc:
            logger.error("Skipping scheduled job '%s' due to invalid cron '%s': %s", job["name"], job["cron"], exc)
            continue
        scheduler.add_job(
            job["func"],
            trigger=trigger,
            id=job["name"],
            name=job["name"],
            max_instances=1,
            coalesce=True,
            replace_existing=True,
        )
        logger.info("Scheduled job '%s' with cron '%s'", job["name"], job["cron"])
    return scheduler


def run_startup_jobs(kernel: Kernel) -> None:
    """Execute registered startup jobs (e.g. collection sync, cleaner, curator, Friday digest)."""
    for job in kernel.scheduled_jobs:
        if job.get("run_on_startup"):
            logger.info("Running startup job '%s'...", job["name"])
            try:
                job["func"]()
            except Exception as exc:
                logger.error("Startup job '%s' failed (continuing daemon startup): %s", job["name"], exc)


def build_cli_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m projectionist", description="Projectionist Chat & Library Daemon")
    parser.add_argument("--config", "-c", default=None, help="Path to config.yaml")
    parser.add_argument("--host", default=None, help="HTTP bind address (default: 0.0.0.0)")
    parser.add_argument("--port", "-p", type=int, default=None, help="HTTP listen port (default: 5000)")
    parser.add_argument(
        "--skip-startup-jobs",
        action="store_true",
        help="Skip running startup jobs on daemon launch",
    )

    sub = parser.add_subparsers(dest="subcommand")
    run_job_p = sub.add_parser("run-job", help="Run a single background job immediately and exit")
    run_job_p.add_argument(
        "job_name",
        help="Name of the registered job to execute (e.g. cleaner, curator, digest, collections_sync)",
    )
    run_job_p.add_argument("--config", "-c", dest="job_config", default=None, help="Path to config.yaml")
    run_job_p.add_argument(
        "--dry-run",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Override dry_run when supported by the job",
    )
    return parser


def main(argv: Optional[list[str]] = None) -> int:
    parser = build_cli_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )

    cfg_path = getattr(args, "job_config", None) or args.config
    try:
        cfg = load_config(cfg_path)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1

    for warning in validate_config(cfg):
        logger.warning("Config warning: %s", warning)

    db = set_db(None)
    kernel = build_kernel(config=cfg, db=db)

    if args.subcommand == "run-job":
        return kernel.run_cli_job(args.job_name, dry_run=args.dry_run)

    if not args.skip_startup_jobs:
        run_startup_jobs(kernel)

    scheduler = create_scheduler(kernel)
    scheduler.start()

    if kernel.dispatcher:
        for ch in kernel.dispatcher.all_channels():
            ch.start(kernel)

    flask_app = create_app(config=cfg, kernel=kernel)
    host = args.host or os.environ.get("HOST", "0.0.0.0")
    port = args.port or int(os.environ.get("PORT", "5000"))

    server = create_server(flask_app, host=host, port=port, threads=8)
    shutdown_once = threading.Event()

    def _handle_signal(signum: int, _frame: Any) -> None:
        if not shutdown_once.is_set():
            shutdown_once.set()
            logger.info("Received signal %s; shutting down Projectionist...", signum)
            raise SystemExit(0)

    for sig_name in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            try:
                signal.signal(sig, _handle_signal)
            except ValueError:
                pass

    logger.info("Projectionist v%s listening on %s:%s", __version__, host, port)
    try:
        server.run()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        try:
            server.close()
        except Exception:
            pass
        if kernel.dispatcher:
            for ch in kernel.dispatcher.all_channels():
                ch.stop()
        scheduler.shutdown(wait=False)
        logger.info("Projectionist stopped cleanly.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
