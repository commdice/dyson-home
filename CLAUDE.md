# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Repository Overview

This is a monorepo containing three independent AI/agent projects plus a subproject:

- **opcode** — Desktop GUI for Claude Code management (TypeScript/React + Rust/Tauri)
- **space-agent** — Browser-first AI agent with Node.js server (JavaScript/Vue)
- **OpenJarvis** — Personal AI framework for on-device LLMs (Python + Rust extensions)
- **projects/claude/smart-connections-mcp** — MCP server for Obsidian Smart Connections (TypeScript/Node.js)
- **projects/second-brain** — Shared AI memory: Markdown vault + SQLite FTS5 + optional Ollama semantic search, exposed via MCP (stdio/HTTP), REST/OpenAPI and CLI (Node.js 22, plain ESM)
- **projects/homelab-diagram** — r/homelab-style network diagram generator, YAML → SVG/PNG (Python; fork of Goblinmine/homelab-diagram)

Each project is fully independent with its own toolchain.

---

## opcode

Desktop app using Tauri 2 (Rust backend) + React 18/Vite 6 frontend, managed with Bun. Has a `justfile` for common tasks.

### Commands
```bash
cd opcode
bun install              # install frontend deps
bun run tauri dev        # dev mode (or: just dev)
bun run tauri build      # production build (or: just build)
bunx tsc --noEmit        # type-check frontend
cd src-tauri && cargo test  # run Rust tests
cargo fmt                # format Rust
cargo check              # check Rust
```

### Architecture
- `src/` — React frontend: components, UI, hooks
- `src-tauri/src/` — Rust backend
  - `commands/` — Tauri IPC command handlers (frontend↔backend bridge)
  - `checkpoint/` — Timeline/versioning system
  - `process/` — Process lifecycle management
- `.github/workflows/` — CI: `build-test.yml`, `build-linux.yml`, `build-macos.yml`, `release.yml`, Claude Code review workflows

---

## space-agent

Browser-first AI agent with a thin Node.js server and a hierarchical frontend module system.

### Commands
```bash
cd space-agent
npm install
npm run dev              # start dev server
node server/dev_server.js  # alternative dev start
npm run desktop:dev      # Electron dev mode
npm run desktop:dist     # Electron production build
node space serve         # production server
```

### Architecture
The frontend uses a layered module system (L0/L1/L2) in `app/`:
- `app/L0/_all/mod/` — Core foundational modules
- `app/share/` — Shared utilities
- `server/` — Node.js backend: `app.js`, `server.js`, `api/`, `router/`, `lib/`
- `commands/` — CLI command definitions

---

## OpenJarvis

Python AI framework for on-device LLMs. Uses `uv` as the package manager, with optional Rust extensions built via `maturin`.

### Commands
```bash
cd OpenJarvis
uv sync                           # install base deps
uv sync --extra server            # include FastAPI server
uv sync --extra dev               # include test/dev deps
uv run maturin develop            # build Rust extensions
uv run pytest tests/ -v           # run tests
uv run pre-commit install         # set up pre-commit hooks (ruff)
```

### Architecture
- `src/openjarvis/` — Main package
  - `agents/` — Agent implementations
  - `engine/` — Inference engine abstractions
  - `channels/` — Integrations (Discord, Telegram, etc.)
  - `evals/` — Evaluation framework
  - `learning/` — Model optimization/training
  - `skills/` — Tool libraries
  - `tools/` — Execution tools
  - `mcp/` — Model Context Protocol support
  - `cli/` — Command-line interface
- `rust/` — Rust extension modules (Cargo workspace)
- `tests/` — pytest test suite
- Docs generated via MkDocs (`mkdocs.yml`)
- CI: `ci.yml` (tests), `pypi-publish.yml` (releases), Claude Code review workflows

---

## projects/claude/smart-connections-mcp

MCP server for Obsidian Smart Connections. TypeScript/Node.js, security-first design.

### Commands
```bash
cd projects/claude/smart-connections-mcp
npm install
npm run build
tsc --noEmit             # type check
```

---

## second-brain

A plain-Markdown personal knowledge base (no code, no toolchain).

- **Start at `second-brain/map.md`**: it says where each type of information lives
  (`memory.md`, `lessons.md`, `decisions.md`, `notes/`, `people/`, `projects/`).
- Keep one topic per file, with lowercase hyphenated file names.
- When answering from it: open only the files the map points to, name the source
  file in the answer, and if the information isn't there, say so instead of guessing.
## projects/second-brain

Personal long-term memory shared by many AI platforms. Markdown files in a vault are the source of truth; `<vault>/.brain/index.db` is a rebuildable FTS5 index (uses built-in `node:sqlite`, Node >= 22.13).

### Commands
```bash
cd projects/second-brain
npm install
npm test                 # node:test — store, semantic (fake Ollama in test/fake-ollama.js), REST, MCP
npm run mcp              # stdio MCP server
npm run serve            # HTTP: /mcp, /memories REST, /openapi.json
./src/cli.js --help      # CLI
```

### Architecture
- `src/store.js` — `Brain` class: vault I/O, front matter (JSON values), index sync, search/ranking
- `src/semantic.js` — optional Ollama embeddings (enabled by `OLLAMA_URL`): background indexing, hybrid keyword+vector recall (RRF), keyword fallback; interfaces call its `recall/remember/related/context/stats` helpers
- `src/mcp.js` — MCP tool definitions shared by stdio and HTTP
- `src/stdio.js`, `src/http.js`, `src/cli.js` — entry points; `src/openapi.js` — REST spec

---

## projects/homelab-diagram

Renders a homelab network diagram from `inventory.yaml`; layout is hand-placed in `build.py`. Has its own `CLAUDE.md` with the adaptation workflow. Needs `rsvg-convert` (librsvg) and the Fira Sans / Fira Code fonts.

### Commands
```bash
cd projects/homelab-diagram
uv sync                    # PyYAML + Pillow
uv run fetch_icons.py      # download service icons into icons/ (once)
uv run build.py            # → out/homelab.svg + .png (redacted) + homelab-animated.svg
uv run build.py --unredacted
uv run unifi_collect.py --host <console> --show-cert           # certificate fingerprint to pin
uv run unifi_collect.py --host <console> --pin <sha256>        # needs UNIFI_API_KEY in the env; read-only → unifi-snapshot.yaml (git-ignored)
python3 -m unittest discover -s tests -v   # collector tests (fake controller)
```

---

## projects/google-reviews

Policy-compliant Google review automation (`reviewbot`): review requests, review monitoring, Claude-drafted replies with human approval. Python + SQLite, stdlib only (optional `anthropic`).

### Commands
```bash
cd projects/google-reviews
uv sync --extra ai --extra dev
uv run pytest -q
uv run reviewbot --help
```

---

## Toolchain Quick Reference

| Project | Package Manager | Runtime |
|---------|----------------|---------|
| opcode  | Bun + Cargo    | Node.js + Rust |
| space-agent | npm       | Node.js 20+ |
| OpenJarvis  | uv + Cargo | Python 3.10+ |
| smart-connections-mcp | npm | Node.js |
| second-brain | npm | Node.js 22.13+ |
| homelab-diagram | uv | Python 3.11+ |
| google-reviews | uv | Python 3.10+ |
