"""
clients/ai.py
Lightweight JSON structured-output client for Gemini and Ollama over `requests`,
with bounded validation retries for library curation and natural-language movie queries.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from typing import Any, Callable, Generator, Optional

import requests

MIN_ROW_KEYS = 10
RETRY_BUDGET = 3
MIN_FILM_YEAR = 1888
INTENT_RETRY_BUDGET = 2
DEFAULT_AI_TIMEOUT = 45.0


class AIParseError(ValueError):
    """Raised when the model returns non-JSON or structurally invalid output."""


@dataclass
class CurationResult:
    """Result schema for generative film collection curation."""
    name: str
    keys: list[int]


@dataclass
class MovieIntent:
    """Extracted intent from a natural-language movie or TV query."""
    title: str
    year: Optional[int] = None


ChatTurn = dict[str, str]  # {"role": "user" | "assistant", "content": "..."}
CompleteFn = Callable[[list[ChatTurn]], str]


class AISession:
    """Minimal chat session executing JSON-mode completions against Gemini or Ollama."""

    def __init__(
        self,
        model: str,
        complete_fn: Optional[CompleteFn] = None,
        timeout: float = DEFAULT_AI_TIMEOUT,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        self.model = model
        self._complete_fn = complete_fn
        self.timeout = timeout
        self.api_key = (api_key or "").strip() or None
        self.base_url = (base_url or "").strip().rstrip("/") or None

    def complete_json(self, messages: list[ChatTurn]) -> str:
        if self._complete_fn is not None:
            return self._complete_fn(messages)

        provider, _, model_name = self.model.partition("/")
        if provider == "gemini":
            return self._call_gemini(model_name or "gemini-3.5-flash-lite", messages)
        if provider == "ollama":
            return self._call_ollama(model_name or "llama3", messages)
        raise ValueError(f"Unknown AI provider '{provider}'. Choose: gemini, ollama")

    def _call_gemini(self, model_name: str, messages: list[ChatTurn]) -> str:
        api_key = self.api_key or os.environ.get("GEMINI_API_KEY", "")
        if not api_key:
            raise ValueError("GEMINI_API_KEY is not set")

        contents = [
            {
                "role": "model" if m["role"] == "assistant" else "user",
                "parts": [{"text": m["content"]}],
            }
            for m in messages
        ]
        resp = requests.post(
            f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent",
            headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
            json={
                "contents": contents,
                "generationConfig": {"responseMimeType": "application/json"},
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        try:
            return str(data["candidates"][0]["content"]["parts"][0]["text"])
        except (KeyError, IndexError, TypeError) as exc:
            raise AIParseError(f"Unexpected Gemini response payload: {data!r}") from exc

    def _call_ollama(self, model_name: str, messages: list[ChatTurn]) -> str:
        base_url = (self.base_url or os.environ.get("OLLAMA_API_BASE", "http://localhost:11434")).rstrip("/")
        resp = requests.post(
            f"{base_url}/api/chat",
            json={
                "model": model_name,
                "messages": messages,
                "format": "json",
                "stream": False,
            },
            timeout=self.timeout,
        )
        resp.raise_for_status()
        data = resp.json()
        try:
            return str(data["message"]["content"])
        except (KeyError, TypeError) as exc:
            raise AIParseError(f"Unexpected Ollama response payload: {data!r}") from exc


def _unwrap_json_object(raw: str) -> dict[str, Any]:
    cleaned = (raw or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        cleaned = "\n".join(lines).strip()

    try:
        parsed = json.loads(cleaned)
    except ValueError as exc:
        raise AIParseError(f"Model output was not valid JSON: {raw!r}") from exc

    if not isinstance(parsed, dict):
        raise AIParseError(f"Expected JSON object from model, got {type(parsed).__name__}")
    inner = parsed.get("result")
    return inner if isinstance(inner, dict) else parsed


def _run_with_retries(
    session: AISession,
    prompt: str,
    budget: int,
    validate_fn: Callable[[dict[str, Any]], Optional[str]],
) -> dict[str, Any]:
    """
    Run `prompt` up to `budget` attempts. If `validate_fn(obj)` returns a failure reason,
    append feedback and retry; if attempts run out, return the first parsed attempt so
    the caller can apply post-filtering or raise.
    """
    messages: list[ChatTurn] = [{"role": "user", "content": prompt}]
    first_parsed: Optional[dict[str, Any]] = None

    for attempt in range(max(1, budget)):
        raw = session.complete_json(messages)
        obj = _unwrap_json_object(raw)
        if first_parsed is None:
            first_parsed = obj

        failure_reason = validate_fn(obj)
        if failure_reason is None:
            return obj

        if attempt < budget - 1:
            messages.append({"role": "assistant", "content": raw})
            messages.append(
                {
                    "role": "user",
                    "content": f"Validation failed: {failure_reason}. Return corrected JSON only.",
                }
            )

    assert first_parsed is not None
    return first_parsed


def curate_row(
    m: AISession,
    movies_json: str,
    exclude_themes_str: str,
    valid_keys: set[int],
) -> CurationResult:
    """
    Ask the model for one themed row of films (`{"name": str, "keys": list[int]}`).
    Retries up to `RETRY_BUDGET` when keys are outside `valid_keys` or fewer than `MIN_ROW_KEYS`.
    """
    prompt = (
        "You are a creative film curator for a personal Plex library.\n"
        "Look at this movie collection and invent ONE unexpected, thematic collection.\n"
        f"{exclude_themes_str}\n"
        "Rules:\n"
        f"- Pick {MIN_ROW_KEYS}–20 films that genuinely fit your theme using ONLY ratingKeys from the library\n"
        "- The name should be punchy and fun (3–6 words)\n"
        "- Return JSON matching: {\"name\": \"Collection Name\", \"keys\": [1, 2, ...]}\n\n"
        f"Movie library:\n{movies_json}"
    )

    def check(obj: dict[str, Any]) -> Optional[str]:
        name = obj.get("name")
        keys = obj.get("keys")
        if not isinstance(name, str) or not name.strip():
            return "name must be a non-empty string"
        if not isinstance(keys, list) or not all(isinstance(k, int) and not isinstance(k, bool) for k in keys):
            return "keys must be a list of integer ratingKeys"
        if len(set(keys)) < MIN_ROW_KEYS or not all(k in valid_keys for k in keys):
            return f"provide at least {MIN_ROW_KEYS} unique ratingKeys that exist in the library"
        return None

    chosen = _run_with_retries(m, prompt, RETRY_BUDGET, check)
    raw_name = str(chosen.get("name") or "").strip()
    raw_keys = chosen.get("keys")
    if not raw_name or not isinstance(raw_keys, list):
        raise AIParseError(f"Malformed curation schema: {chosen!r}")

    int_keys = [int(k) for k in raw_keys if isinstance(k, int) and not isinstance(k, bool)]
    valid = [k for k in dict.fromkeys(int_keys) if k in valid_keys]
    if len(valid) < MIN_ROW_KEYS:
        raise ValueError(f"only {len(valid)} of {len(int_keys)} returned keys are in the library")
    return CurationResult(name=raw_name, keys=valid)


def _year_is_plausible(year: Any) -> bool:
    if year is None:
        return True
    if isinstance(year, bool) or not isinstance(year, int):
        return False
    return MIN_FILM_YEAR <= year <= date.today().year + 2


def read_movie(m: AISession, text: str) -> MovieIntent:
    """
    Resolve a natural-language query or trivia description into `MovieIntent(title, year)`.
    Retries once on blank title or implausible year; drops still-implausible years if title is valid.
    """
    prompt = (
        "You are a movie concierge. Resolve the user's query (which may be a title or trivia like "
        "'the movie with the guy who has scissors for hands') to the exact official movie or TV show title "
        "and optional release year.\n"
        "If the query already looks like a specific title, keep it verbatim instead of substituting a different "
        "or older title. If the user specifies a year, preserve that year; otherwise use null unless the query "
        "clearly identifies a specific release.\n"
        "Return JSON matching: {\"title\": \"Official Title\", \"year\": 1990} (use null for year if unspecified).\n\n"
        f"Query: {text}"
    )

    def check(obj: dict[str, Any]) -> Optional[str]:
        title = obj.get("title")
        year = obj.get("year")
        if not isinstance(title, str) or not title.strip():
            return "title must be a non-empty string"
        if not _year_is_plausible(year):
            return f"year must be null or an integer between {MIN_FILM_YEAR} and {date.today().year + 2}"
        return None

    chosen = _run_with_retries(m, prompt, INTENT_RETRY_BUDGET, check)
    raw_title = chosen.get("title")
    if not isinstance(raw_title, str) or not raw_title.strip():
        raise ValueError("no title in the model's answer")

    raw_year = chosen.get("year")
    year_val = raw_year if _year_is_plausible(raw_year) else None
    return MovieIntent(title=raw_title.strip(), year=year_val)


def resolve_ai_settings(
    cfg: dict[str, Any],
    default_model: str = "gemini-3.5-flash-lite",
) -> tuple[str, Optional[str], Optional[str]]:
    """Resolve '<provider>/<model>', optional API key, and optional base URL without mutating os.environ."""
    ai_cfg = cfg.get("ai", {}) if isinstance(cfg, dict) else {}
    provider_name = ai_cfg.get("provider", "gemini")
    model = ai_cfg.get("model", "")
    api_key = str(ai_cfg.get("api_key") or "").strip() or None

    if provider_name == "gemini":
        model_name = model or default_model
        return f"gemini/{model_name}", api_key, None

    if provider_name == "ollama":
        base_url = str(ai_cfg.get("base_url") or "http://localhost:11434").strip().rstrip("/")
        model_name = model or "llama3"
        return f"ollama/{model_name}", None, base_url

    raise ValueError(f"Unknown AI provider '{provider_name}'. Choose: gemini, ollama")


def setup_ai_env(cfg: dict[str, Any], default_model: str = "gemini-3.5-flash-lite") -> str:
    """Validate AI provider settings and return '<provider>/<model>' without mutating os.environ."""
    model_spec, _, _ = resolve_ai_settings(cfg, default_model=default_model)
    return model_spec


@contextmanager
def ai_session(
    model: str,
    api_key: Optional[str] = None,
    base_url: Optional[str] = None,
) -> Generator[AISession, None, None]:
    """Context manager yielding a lightweight AISession."""
    yield AISession(model=model, api_key=api_key, base_url=base_url)
