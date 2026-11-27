<!--
AGENTS.md: Instructions for AI coding assistants (Google Antigravity, Claude Code, Cursor, Copilot, Codex, etc.)
-->

# Agent Guidelines for Projectionist

## 1. Quick Reference

Activate `.venv` (or invoke `.venv/bin/python` on macOS/Linux, `.venv\Scripts\python.exe` on Windows):

```bash
pip install -r requirements-dev.txt          # Install runtime + test dependencies
python -m pytest tests/ -v                   # Run default offline test suite
python -m pytest tests/ -m integration -v    # Opt-in live service integration tests
python -m pytest tests/ -m live_llm -v       # Opt-in live LLM tests
python -m projectionist --help               # Daemon & CLI entrypoint
cd docs && npm ci && npm run docs:build      # Build VitePress docs & verify links
```

## 2. Directory Structure

| Path | Contents |
| --- | --- |
| `projectionist/__main__.py` | `python -m projectionist` CLI entrypoint |
| `projectionist/app.py` | Daemon composition root, Waitress WSGI server (`/health`, `/overseerr`, `/whatsapp`), APScheduler |
| `projectionist/config.py` | YAML + environment-variable loader and `validate_config()` startup diagnostics |
| `projectionist/db.py` | Thread-safe SQLite WAL database wrapper and plugin schema registration hooks |
| `projectionist/core/` | Always-on Chat Core (`engine.py`, `models.py`, `dialogs.py`, `requests.py`, `collections.py`, `commands.py`, `answers.py`, `protection.py`, `events.py`) |
| `projectionist/channels/` | Hexagonal chat adapters (`whatsapp.py`, `telegram.py`, `discord.py`, `base.py`) |
| `projectionist/sources/` | External link & list resolvers (`letterboxd.py`, `base.py`) |
| `projectionist/clients/` | Configured backend service clients (`plex.py`, `overseerr.py`, `radarr.py`, `sonarr.py`, `ai.py`) |
| `projectionist/plugins/` | Optional scheduled plugins (`cleaner/`, `curator/`, `digest/`) |
| `docs/` | VitePress documentation site and theme |
| `tests/` | Offline unit, channel, core, source, and plugin test suites |

## 3. Coding & Safety Standards

- **Type annotations**: Include type hints on new functions, methods, and dataclasses.
- **Present-tense comments only**: Preserve unrelated docstrings and comments. Do not write comments mentioning older implementations, removed modules, or how code worked previously.
- **Secret hygiene**: Never print, log, or stage values from `config.yaml`, `.env`, or `data/`. Redact tokens from any URLs that could appear in exception messages.
- **Offline test isolation**: `tests/conftest.py` gives every test an isolated temporary SQLite database and blocks unmocked mutating HTTP requests (`POST`, `PUT`, `PATCH`, `DELETE`) and live Discord gateway connections. Keep default tests 100% offline.
- **Test discipline**: Mirror source layout under `tests/` (`test_*.py`). When a test fails, fix the underlying bug rather than weakening the assertion unless the test expectation itself is wrong.
- **GitHub Actions safety**: Never interpolate `${{ ... }}` directly inside `run:` shell commands in `.github/workflows/*.yml`; pass untrusted or dynamic values through `env:` first.

## 4. Documentation Rules (`docs/`)

- Pages live in `docs/` and build with VitePress (`docs/.vitepress/config.mts`).
- **Keep docs in sync**: Whenever code changes affect behavior, commands, configuration (`config.example.yaml`), channels, sources, plugins, or architecture, scan `docs/` (and `README.md`) and update any affected pages in the same change.
- **Version & deprecation notes**: Because `docs/` deploys continuously from `main` to GitHub Pages, mark new unreleased features, version-gated options, or deprecations explicitly using VitePress `<Badge>` tags (e.g. `<Badge type="warning" text="unreleased" />`, `<Badge type="info" text="v1.1+" />`, `<Badge type="danger" text="deprecated" />`) or version callouts, and swap `unreleased` badges for the release version when cutting a release.
- Keep prose concise, casual, and confident without sounding formal or verbose.
- **No emojis** anywhere in `docs/`.
- **No mid-sentence dashes**: Do not use em-dashes, en-dashes, or spaced hyphens (` - `) to break up clauses. Standard hyphens in compound words (`in-process`, `read-only`, `re-promote`, `AI-themed`, `thread-safe`) and `-` for Markdown bullet lists are normal and expected.
- Use VitePress Markdown extensions (`::: code-group`, `::: tip`, `::: info`, `::: warning`, `::: details`, `<Badge>`) when they make pages easier to scan.
- Always run `npm run docs:build` inside `docs/` after editing documentation to catch broken links or syntax errors.

## 5. Commits & AI Attribution

Use Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`).

When an AI coding assistant authors or co-authors a commit, include an `Assisted-by:` trailer in the commit footer with the tool's common name (do not add `Signed-off-by:` in an AI tool's name):

```text
feat(sonarr): add episode queue progress formatting

Assisted-by: Google Antigravity
```

## 6. Self-Review Before Finishing

1. Does `python -m pytest tests/ -v` pass?
2. Were unit tests added or updated for new behavior?
3. Were `docs/` and `config.example.yaml` audited for accuracy, including version or deprecation `<Badge>` notes for post-release changes, and does `cd docs && npm run docs:build` succeed cleanly?
4. Does `git status` confirm no `.env`, `config.yaml`, or `data/` files are staged?
