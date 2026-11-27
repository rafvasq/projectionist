# Contributing to Projectionist

## Development setup

```bash
git clone https://github.com/rafvasq/projectionist.git
cd projectionist
python -m venv .venv
```

Activate the virtual environment and install dependencies:

- **Mac/Linux**: `source .venv/bin/activate && pip install -r requirements-dev.txt`
- **Windows**: `.venv\Scripts\activate && pip install -r requirements-dev.txt`

Copy the example configuration:

```bash
cp config.example.yaml config.yaml
```

Run the daemon or trigger individual jobs:

```bash
python -m projectionist --help
python -m projectionist run-job cleaner --dry-run
python -m projectionist run-job curator
python -m projectionist run-job digest
```

To build and run with Docker locally:

```bash
docker compose up -d
```

## Running tests

```bash
python -m pytest tests/ -v
```

Tests run offline by default on every PR and push to `main`. Every test automatically gets an isolated temporary SQLite database and outbound mutating HTTP calls are blocked in `tests/conftest.py`.

## Documentation

The documentation site in `docs/` is built with VitePress (Node.js 20+), so its dependencies live in `docs/package.json` rather than a Python `requirements` file:

```bash
cd docs
npm ci

# Start local dev server at http://localhost:5173/projectionist/
npm run docs:dev

# Verify production build and check for dead links
npm run docs:build
npm run docs:preview
```

Pushes to `main` touching `docs/` deploy automatically to GitHub Pages via `.github/workflows/docs.yml`. When changing behavior, commands, or configuration, update the matching `docs/` pages in the same PR and tag unreleased, version-specific, or deprecated options with VitePress `<Badge>` markers (`unreleased`, `v1.1+`, `deprecated`).

---

## Project structure

```text
projectionist/
├── projectionist/
│   ├── __main__.py         # `python -m projectionist` CLI entrypoint
│   ├── app.py              # Daemon builder, Waitress WSGI server & APScheduler
│   ├── config.py           # Unified YAML + environment-variable configuration
│   ├── db.py               # Embedded SQLite (WAL) database & schema hooks
│   ├── core/               # Always-on Chat Core (Kernel, dialogs, requests, collections, commands)
│   ├── channels/           # Hexagonal chat adapters (whatsapp, telegram, discord)
│   ├── sources/            # External link & list resolvers (letterboxd)
│   ├── plugins/            # Optional cron-driven plugins (cleaner, curator, digest)
│   └── clients/            # Configured backend service clients (plex, overseerr, radarr, sonarr, ai)
├── docs/                   # VitePress documentation site & theme
├── tests/                  # Offline unit, channel, core, source, plugin, and opt-in integration suites
├── AGENTS.md               # Instructions & guardrails for AI coding assistants
├── config.example.yaml
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

---

## Extending Projectionist

- **New slash command**: Register a `CommandSpec` in `projectionist/core/commands.py` (or inside a plugin's `setup(kernel)`).
- **New link or list source**: Implement `Source` in `projectionist/sources/<name>.py` and add it to `BUILTIN_SOURCE_CLASSES` in `projectionist/sources/__init__.py`.
- **New chat channel**: Implement `Channel` in `projectionist/channels/<name>.py` and add it to `build_kernel()` in `projectionist/app.py`.
- **New optional plugin**: Implement `Plugin` (`is_enabled`, `setup(kernel)`) under `projectionist/plugins/<name>/` and add it to `BUILTIN_PLUGINS` in `projectionist/plugins/__init__.py`.

---

## Commits & AI coding assistants

Follow Conventional Commits (`feat:`, `fix:`, `docs:`, `test:`, `refactor:`, `chore:`) and keep pull requests focused with offline unit tests covering new behavior.

AI-assisted development is welcome, and you are responsible for reviewing and understanding every change before submitting. Agents working in this repository follow [`AGENTS.md`](AGENTS.md) and include an `Assisted-by:` trailer in commit messages identifying the tool used:

```text
Assisted-by: Google Antigravity
```
