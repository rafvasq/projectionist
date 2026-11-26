"""
core/commands.py
Core Capability #3: Command Registry & Core Admin Slash Commands.
Supports movies and TV shows across Plex, Radarr, Sonarr, and Overseerr,
plus dynamic command registration from optional plugins.
"""

from __future__ import annotations

import difflib
import logging
import re
import unicodedata
from dataclasses import dataclass
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable, Optional

from projectionist.core import answers
from projectionist.core.models import Choice, OutgoingMessage
from projectionist.core.protection import movie_protect_labels, primary_protect_label

if TYPE_CHECKING:
    from projectionist.core.engine import Kernel

logger = logging.getLogger(__name__)

WAITING_KEEP_CHOICE = "WAITING_KEEP_CHOICE"
LEAVING_SOON = "Leaving Soon"
MAX_CHOICES = 5
FUZZY_CUTOFF = 0.78
_PLEX_DOWN = "❌ Plex isn't available right now."


@dataclass
class CommandContext:
    sender: str
    kernel: Kernel

    @property
    def plex(self) -> Any:
        return self.kernel.plex

    @property
    def radarr(self) -> Any:
        return self.kernel.radarr

    @property
    def sonarr(self) -> Any:
        return self.kernel.sonarr

    @property
    def overseerr(self) -> Any:
        return self.kernel.overseerr

    @property
    def config(self) -> dict[str, Any]:
        return self.kernel.config


CommandHandler = Callable[[CommandContext, str], str | OutgoingMessage]


@dataclass(frozen=True)
class CommandSpec:
    name: str
    usage: str
    summary: str
    handler: CommandHandler
    admin_only: bool = True


class CommandRegistry:
    """Extensible registry of slash commands for Core and enabled Plugins."""

    def __init__(self) -> None:
        self._commands: dict[str, CommandSpec] = {}

    def register(self, spec: CommandSpec) -> None:
        self._commands[spec.name.lower()] = spec

    def get(self, name: str) -> Optional[CommandSpec]:
        return self._commands.get(name.lower())

    def all(self) -> list[CommandSpec]:
        """All registered commands, keeping /help last."""
        specs = [s for k, s in self._commands.items() if k != "help"]
        if "help" in self._commands:
            specs.append(self._commands["help"])
        return specs

    def dispatch(self, text: str, ctx: CommandContext) -> Optional[OutgoingMessage]:
        parsed = parse_command(text)
        if parsed is None:
            return None
        name, args = parsed
        spec = self.get(name)
        if spec is None:
            return OutgoingMessage(f"❓ Unknown command /{name}. Try /help.")
        try:
            res = spec.handler(ctx, args)
            return res if isinstance(res, OutgoingMessage) else OutgoingMessage(str(res))
        except Exception as exc:
            logger.error("Command /%s failed: %s", name, exc)
            return OutgoingMessage(f"❌ Something went wrong running /{name}.")


# ==============================================================================
# Parsing & Library Title Matching
# ==============================================================================

def parse_command(text: str) -> Optional[tuple[str, str]]:
    """
    Return (name, args) if `text` is a slash command, else None.
    Strips optional '@BotName' suffix on the command token (e.g. '/status@MyBot' -> 'status').
    """
    text = (text or "").strip()
    if not text.startswith("/"):
        return None
    parts = text[1:].split(None, 1)
    raw_cmd = parts[0].lower() if parts else ""
    cmd_name = raw_cmd.split("@", 1)[0]
    cmd_args = parts[1].strip() if len(parts) > 1 else ""
    return cmd_name, cmd_args


def split_title_year(args: str) -> tuple[str, Optional[int]]:
    """Split a trailing year, e.g. 'Heat 1995' or 'Heat (1995)', from a title query."""
    match = re.match(r"^(.*?)\s*\(?((?:19|20)\d{2})\)?$", args.strip())
    if match and match.group(1).strip():
        return match.group(1).strip(), int(match.group(2))
    return args.strip(), None


def _normalize(value: str) -> str:
    """Lowercase, fold accents, drop punctuation and a leading article ('The Heat' -> 'heat')."""
    folded = unicodedata.normalize("NFKD", (value or "").casefold())
    tokens = re.sub(r"[^\w\s]", " ", "".join(c for c in folded if not unicodedata.combining(c))).split()
    if len(tokens) > 1 and tokens[0] in {"the", "a", "an"}:
        tokens = tokens[1:]
    return " ".join(tokens)


def _match(
    index: list[tuple[Any, str]],
    title: str,
    year: Optional[int],
    fuzzy: bool = True,
) -> tuple[list[Any], bool]:
    """Return (items, exact): exact title, else all words in any order, else fuzzy (typos)."""
    needle = _normalize(title)
    if not needle:
        return [], False
    pool = [(m, n) for m, n in index if year is None or m.year == year]
    order = lambda m: (_normalize(m.title), m.year or 0)  # noqa: E731

    exact = [m for m, n in pool if n == needle]
    if exact:
        return sorted(exact, key=order), True
    words = set(needle.split())
    found = [m for m, n in pool if words <= set(n.split())]
    if found:
        return sorted(found, key=order), False
    if not fuzzy:
        return [], False
    scored = sorted(
        ((difflib.SequenceMatcher(None, needle, n).ratio(), m) for m, n in pool),
        key=lambda pair: (-pair[0], order(pair[1])),
    )
    return [m for ratio, m in scored if ratio >= FUZZY_CUTOFF], False


def find_movies(items: list[Any], query: str) -> tuple[list[Any], bool]:
    """Match a '<title> [year]' query against library movies/shows. Returns (items, exact)."""
    index = [(m, _normalize(m.title)) for m in items]
    title, year = split_title_year(query)
    found, exact = _match(index, title, year)
    if not found and year is not None:
        # The number may belong to the title ('Blade Runner 2049'). Don't fuzz that retry,
        # so an explicit year still narrows typo matches.
        found, exact = _match(index, query, None, fuzzy=False)
    return found, exact


def load_library_movies(plex: Any) -> tuple[Optional[list[Any]], Optional[str]]:
    """Fresh movie list from Plex, or an error reply as the second item."""
    if plex is None:
        return None, _PLEX_DOWN
    try:
        return plex.fetch_movies(force_refresh=True), None
    except Exception as exc:
        logger.error("Could not fetch Plex movies: %s", exc)
        return None, "❌ Couldn't reach Plex."


def load_library_all(plex: Any) -> tuple[Optional[list[Any]], Optional[str]]:
    """Fresh combined movie + TV show list from Plex, or an error reply."""
    movies, error = load_library_movies(plex)
    if error:
        return None, error
    shows: list[Any] = []
    if hasattr(plex, "fetch_shows"):
        try:
            res = plex.fetch_shows(force_refresh=True)
            if isinstance(res, list):
                shows = res
        except Exception as exc:
            logger.warning("Could not fetch Plex TV shows: %s", exc)
    return list(movies or []) + shows, None


# ==============================================================================
# Core Command Handlers
# ==============================================================================

_label = answers.movie_label


def _keep_change(ctx: CommandContext, args: str, action: str) -> str | OutgoingMessage:
    verb = f"/{action}"
    if not args:
        return f"Usage: {verb} <title> [year]\nExample: {verb} Heat 1995"
    items, error = load_library_all(ctx.plex)
    if error:
        return error

    matches, exact = find_movies(items or [], args)
    if not matches:
        return f"❌ No title matching '{args}' in your Plex library. {verb} only works on titles you already have."

    protect_lbl = primary_protect_label(ctx.config)
    candidates = matches
    if action == "unkeep":
        candidates = [m for m in matches if movie_protect_labels(m, ctx.config)]
        if not candidates:
            if len(matches) > 1:
                return f"ℹ️ None of the {len(matches)} matches for '{args}' are tagged {protect_lbl}."
            return f"ℹ️ *{_label(matches[0])}* isn't tagged {protect_lbl}."

    if exact and len(candidates) == 1:
        item = candidates[0]
        return apply_keep_change(
            ctx,
            action,
            item.ratingKey,
            _label(item),
            library_name=getattr(item, "library_name", None),
        )

    shown = candidates[:MAX_CHOICES]
    has_tv = any(getattr(m, "media_type", "movie") == "tv" for m in shown)
    options = {
        str(i): {
            "ratingKey": m.ratingKey,
            "title": _label(m),
            "display": _label(m, show_type_icon=has_tv),
            "library": getattr(m, "library_name", None),
        }
        for i, m in enumerate(shown, 1)
    }
    ctx.kernel.dialogs.set(ctx.sender, WAITING_KEEP_CHOICE, {"action": action, "options": options})

    if len(shown) == 1:
        disp = options["1"]["display"]
        return OutgoingMessage(
            text=f"Did you mean *{disp}*?",
            choices=(Choice("1", f"{action.capitalize()} {disp}"),),
            include_cancel=True,
        )

    prompt_text = f"Which one should I {action}?"
    if len(candidates) > len(shown):
        prompt_text += f"\n(Showing top {len(shown)} of {len(candidates)} — add the year to narrow it down.)"
    return OutgoingMessage(
        text=prompt_text,
        choices=tuple(Choice(k, v["display"]) for k, v in options.items()),
        include_cancel=True,
    )


def apply_keep_change(
    ctx: CommandContext,
    action: str,
    rating_key: int,
    title: str,
    library_name: Optional[str] = None,
) -> str:
    """Add or remove the protection label on one movie or TV show and describe the result."""
    if ctx.plex is None:
        return _PLEX_DOWN
    protect_lbl = primary_protect_label(ctx.config)
    kw = {"library_name": library_name} if library_name else {}
    try:
        if action == "keep":
            if ctx.plex.add_label([rating_key], protect_lbl, **kw):
                rescued = any(hook(rating_key) for hook in ctx.kernel.protect_hooks)
                saved = " It's off the deletion queue." if rescued else ""
                return f"🔒 *{title}* is now tagged {protect_lbl}.{saved}"
            return f"❌ Couldn't tag *{title}*. Check the logs."

        items, error = load_library_all(ctx.plex)
        if error:
            return error
        target = next((m for m in (items or []) if m.ratingKey == rating_key), None)
        if target is None:
            return f"❌ *{title}* is no longer in your Plex library."
        labels = movie_protect_labels(target, ctx.config)
        if not labels:
            return f"ℹ️ *{title}* isn't tagged {protect_lbl}."
        target_lib = library_name or getattr(target, "library_name", None)
        rm_kw = {"library_name": target_lib} if target_lib else {}
        if sum(ctx.plex.remove_label([rating_key], lbl, **rm_kw) for lbl in labels) < len(labels):
            return f"❌ Couldn't fully untag *{title}*. Check the logs."
        return f"🔓 *{title}* is no longer tagged {protect_lbl}."
    except Exception as exc:
        logger.error("Error applying /%s to %s: %s", action, title, exc)
        return f"❌ Something went wrong updating *{title}*."


def _named(title: str) -> Any:
    return SimpleNamespace(title=title, year=None)


def cmd_drop(ctx: CommandContext, args: str) -> str | OutgoingMessage:
    if not args:
        return "Usage: /drop <collection>\nExample: /drop Girl Bands"
    if ctx.plex is None:
        return _PLEX_DOWN
    try:
        names = [n for n in ctx.plex.list_collections() if n != LEAVING_SOON]
        found, _ = _match([(c, _normalize(c.title)) for c in map(_named, names)], args, None)
        if not found:
            return f"❌ No collection matching '{args}'."
        if len(found) > 1:
            return "Several collections match, be more specific:\n" + "\n".join(
                f"• {c.title}" for c in found[:MAX_CHOICES]
            )
        name = found[0].title
        films = len(ctx.plex.collection_keys(name))
    except Exception as exc:
        logger.error("Could not look up collections: %s", exc)
        return "❌ Couldn't reach Plex."

    tracked = ctx.kernel.tracker.list_tracked() if ctx.kernel.tracker else {}
    pending = sum(
        1 for i in tracked.get(name, {}).get("items", {}).values() if i.get("status") == "pending"
    )
    options = {"1": {"title": name, "unprotect": False}, "2": {"title": name, "unprotect": True}}
    ctx.kernel.dialogs.set(ctx.sender, WAITING_KEEP_CHOICE, {"action": "drop", "options": options})

    protect_lbl = primary_protect_label(ctx.config)
    note = (
        f"\n{pending} not downloaded yet; they stay requested in Overseerr but will no longer join a collection."
        if pending
        else ""
    )
    return OutgoingMessage(
        text=f"Drop the collection *{name}* ({films} films)?{note}",
        choices=(
            Choice("1", "Delete it; the films stay protected"),
            Choice("2", f"Delete it and remove {protect_lbl} from its films"),
        ),
        include_cancel=True,
    )


def apply_drop(ctx: CommandContext, name: str, unprotect: bool) -> str:
    """Delete a collection, stop tracking it, and optionally remove protection from its films."""
    if ctx.plex is None:
        return _PLEX_DOWN
    protect_lbl = primary_protect_label(ctx.config)
    try:
        keys = ctx.plex.collection_keys(name)
        if not ctx.plex.delete_collection(name):
            return f"❌ *{name}* is no longer in Plex."
        if ctx.kernel.tracker:
            ctx.kernel.tracker.remove_collection(name)
        if unprotect and keys and ctx.plex.remove_label(keys, protect_lbl) < len(keys):
            return f"⚠️ Deleted *{name}*, but {protect_lbl} couldn't be removed from every film. Check the logs."
    except Exception as exc:
        logger.error("Error dropping collection %s: %s", name, exc)
        return f"❌ Something went wrong dropping *{name}*."
    return f"🗑️ Deleted *{name}*." + (
        f" {protect_lbl} removed from {len(keys)} films." if unprotect else " Its films stay protected."
    )


def cmd_recent(ctx: CommandContext, args: str) -> str:
    days = 7
    if args:
        if not args.isdigit() or not 1 <= int(args) <= 365:
            return "Usage: /recent [days]\nExample: /recent 14 (1 to 365 days, default 7)"
        days = int(args)
    items, error = load_library_all(ctx.plex)
    return error or answers.recent(items or [], days)


def cmd_downloads(ctx: CommandContext, args: str) -> str:
    rad_cfg = bool(ctx.radarr is not None and ctx.radarr.is_configured)
    son_cfg = bool(ctx.sonarr is not None and ctx.sonarr.is_configured)
    if not rad_cfg and not son_cfg:
        return "❌ Radarr isn't configured." if ctx.sonarr is None else "❌ Neither Radarr nor Sonarr is configured."

    rad_q = ctx.radarr.get_queue() if rad_cfg else ([], 0)
    son_q = ctx.sonarr.get_queue() if son_cfg else ([], 0)

    if rad_cfg and rad_q is None and (not son_cfg or son_q is None):
        return "❌ Couldn't reach Radarr." if not son_cfg else "❌ Couldn't reach Radarr or Sonarr."
    if son_cfg and son_q is None and not rad_cfg:
        return "❌ Couldn't reach Sonarr."

    return answers.downloading(rad_q or ([], 0), son_q or ([], 0))


def cmd_monitored(ctx: CommandContext, args: str) -> str:
    rad_cfg = bool(ctx.radarr is not None and ctx.radarr.is_configured)
    son_cfg = bool(ctx.sonarr is not None and ctx.sonarr.is_configured)
    if not rad_cfg and not son_cfg:
        return "❌ Radarr isn't configured." if ctx.sonarr is None else "❌ Neither Radarr nor Sonarr is configured."

    rad_q = ctx.radarr.get_queue() if rad_cfg else ([], 0)
    rad_m = ctx.radarr.get_missing() if rad_cfg else ([], 0)
    son_q = ctx.sonarr.get_queue() if son_cfg else ([], 0)
    son_m = ctx.sonarr.get_missing() if son_cfg else ([], 0)

    rad_failed = rad_cfg and (rad_q is None or rad_m is None)
    son_failed = son_cfg and (son_q is None or son_m is None)
    if rad_failed and (not son_cfg or son_failed):
        return "❌ Couldn't reach Radarr." if not son_cfg else "❌ Couldn't reach Radarr or Sonarr."
    if son_failed and not rad_cfg:
        return "❌ Couldn't reach Sonarr."

    return answers.monitored(
        radarr_queue=None if rad_failed else rad_q,
        radarr_missing=None if rad_failed else rad_m,
        sonarr_queue=None if son_failed else son_q,
        sonarr_missing=None if son_failed else son_m,
    )


def cmd_collections(ctx: CommandContext, args: str) -> str:
    tracked = ctx.kernel.tracker.list_tracked() if ctx.kernel.tracker else {}
    if not tracked:
        return "No collections are waiting on downloads. Paste a Letterboxd list link to create one."
    lines = []
    for title, data in tracked.items():
        items = data.get("items", {}) if isinstance(data, dict) else {}
        ready = sum(1 for it in items.values() if isinstance(it, dict) and it.get("status") == "available")
        icon = "✅" if items and ready == len(items) else "⏳"
        lines.append(f"{icon} *{title}*: {ready}/{len(items)} ready")
    return "📁 *Collections waiting on downloads*\n" + "\n".join(lines)


def cmd_status(ctx: CommandContext, args: str) -> str:
    movies, error = load_library_movies(ctx.plex)
    if error:
        lines = [f"❌ Plex: {'not available' if ctx.plex is None else 'unreachable'}"]
    else:
        shows: list[Any] = []
        has_tv = False
        if hasattr(ctx.plex, "has_tv_library") and callable(ctx.plex.has_tv_library):
            try:
                has_tv = bool(ctx.plex.has_tv_library())
                if has_tv:
                    res = ctx.plex.fetch_shows(force_refresh=True)
                    if isinstance(res, list):
                        shows = res
            except Exception:
                has_tv = False
        plex_summary = f"{len(movies or [])} movies, {len(shows)} shows" if has_tv else f"{len(movies or [])} movies"
        lines = [f"✅ Plex: {plex_summary}"]

    if ctx.radarr is None or not ctx.radarr.is_configured:
        lines.append("⚪ Radarr: not configured")
    else:
        lines.append("✅ Radarr: up" if ctx.radarr.get_queue() is not None else "❌ Radarr: unreachable")

    if ctx.sonarr is not None and ctx.sonarr.is_configured:
        lines.append("✅ Sonarr: up" if ctx.sonarr.get_queue() is not None else "❌ Sonarr: unreachable")
    else:
        lines.append("⚪ Sonarr: not configured")

    if ctx.overseerr is None or not ctx.overseerr.is_configured:
        lines.append("⚪ Overseerr: not configured")
    else:
        lines.append("✅ Overseerr: up" if ctx.overseerr.is_reachable() else "❌ Overseerr: unreachable")

    for provider in ctx.kernel.status_providers:
        try:
            extra = provider()
            if extra:
                lines.append(extra)
        except Exception as exc:
            logger.error("Status provider failed: %s", exc)

    return "🩺 *Status*\n" + "\n".join(lines)


def cmd_help(ctx: CommandContext, args: str) -> str:
    specs = ctx.kernel.commands.all()
    lines = ["*Commands*"] + [f"{s.usage} - {s.summary}" for s in specs]
    lines.append("\nAnything else is treated as a movie or show to request, or paste a Letterboxd link.")
    return "\n".join(lines)


def _run_keep_choice_async(kernel: Kernel, sender: str, action: str, selected: dict[str, Any]) -> None:
    ctx = CommandContext(sender=sender, kernel=kernel)
    if action == "drop":
        reply = apply_drop(ctx, selected["title"], bool(selected.get("unprotect", False)))
    else:
        reply = apply_keep_change(
            ctx,
            action,
            int(selected["ratingKey"]),
            str(selected.get("title", "")),
            library_name=selected.get("library"),
        )
    kernel.send(sender, OutgoingMessage(reply))


def handle_keep_choice(
    kernel: Kernel,
    sender: str,
    choice: str,
    payload: dict[str, Any],
    reply: Any,
) -> None:
    """Continuation handler for WAITING_KEEP_CHOICE (/keep, /unkeep, /drop)."""
    options = payload.get("options", {})
    action = payload.get("action", "keep")
    selected = options[choice]
    kernel.dialogs.clear(sender)
    kernel.spawn(_run_keep_choice_async, kernel, sender, action, selected)


def register_core_commands(registry: CommandRegistry) -> None:
    """Register all built-in Chat Core admin slash commands."""
    for spec in (
        CommandSpec("keep", "/keep <title> [year]", "protect a movie or show in Plex from cleanup", lambda c, a: _keep_change(c, a, "keep")),
        CommandSpec("unkeep", "/unkeep <title> [year]", "remove protection from a movie or show", lambda c, a: _keep_change(c, a, "unkeep")),
        CommandSpec("drop", "/drop <collection>", "delete a collection, optionally unprotecting its films", cmd_drop),
        CommandSpec("recent", "/recent [days]", "movies and shows added lately (default 7 days)", cmd_recent),
        CommandSpec("downloads", "/downloads", "active movie and TV downloads, with progress and ETA", cmd_downloads),
        CommandSpec("monitored", "/monitored", "movies and TV episodes waiting for a release", cmd_monitored),
        CommandSpec("collections", "/collections", "collections still waiting on downloads", cmd_collections),
        CommandSpec("status", "/status", "health of Plex, Radarr, Sonarr, Overseerr and plugins", cmd_status),
        CommandSpec("help", "/help", "show this list", cmd_help),
    ):
        registry.register(spec)
