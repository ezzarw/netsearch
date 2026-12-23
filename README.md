# netsearch

Portable, strictly **read-only** deep social & web research skill for AI coding agents (**OpenCode**, **Claude Code**, **Codex**, **Antigravity**, **Cursor**, etc.).

Zero MCP servers required. Drop this folder into your agent's skills directory and every agent gets the same recursive search playbook + cross-OS CLI tools for **X (Twitter)**, **Meta Threads**, and **Reddit**.

## Features

- **Zero MCP overhead:** 0 tool schemas loaded into context until the skill is invoked.
- **Strictly read-only:** No post, reply, like, follow, edit, or delete code anywhere.
- **Progressive dependencies:**
  - **Reddit** (keyless Arctic Shift archive) and **public X** (`tweet`, `thread`, `replies`, `timeline` via FxTwitter/oEmbed) work with **Python 3.10+ stdlib only**.
  - **Authenticated X GraphQL** (`search`, `users`, `profile`, `followers`, `following`, `trends`) uses cookies + self-healing `queryId` extraction from `x.com/i/embed` + `x-client-transaction-id`.
  - **Threads** uses Playwright headless Chromium with Relay JSON (`thread_items`) extraction and **multi-query batching** in a single browser launch.
- **Cross-OS & server-ready:** Works on Linux, macOS, Windows, and headless servers. Dynamic OS-aware config path (`$NETSEARCH_HOME`, `~/.config/netsearch/`, or `%APPDATA%\netsearch\`).
- **Token-efficient output:** Compact text by default (strips bloated CDN media URLs unless `--media` is passed), clean flat JSON via `--json`.

## Install as an Agent Skill

```sh
# Universal (~/.agents/skills) — OpenCode, Codex, etc.
git clone https://github.com/ezzarw/netsearch ~/.agents/skills/netsearch

# Claude Code
git clone https://github.com/ezzarw/netsearch ~/.claude/skills/netsearch
```

Check capabilities:

```sh
~/.agents/skills/netsearch/scripts/netsearch doctor
```

Install optional dependencies (creates a skill-local `.venv` via `uv` if available, else `python -m venv`):

```sh
# Everything (X cookie search + Threads Playwright Chromium)
~/.agents/skills/netsearch/scripts/netsearch setup --all

# Or pick only what you need
~/.agents/skills/netsearch/scripts/netsearch setup --x
~/.agents/skills/netsearch/scripts/netsearch setup --threads
```

## Optional Cookie Auth (Recommended: secondary account)

Cookies are stored outside the repo in your OS config dir with mode `600`:

```sh
# Interactive hidden input
~/.agents/skills/netsearch/scripts/netsearch auth x
~/.agents/skills/netsearch/scripts/netsearch auth threads
~/.agents/skills/netsearch/scripts/netsearch auth reddit

# Or import from a Cookie-Editor JSON export
~/.agents/skills/netsearch/scripts/netsearch auth x --from-json ~/Downloads/x-cookies.json
~/.agents/skills/netsearch/scripts/netsearch auth threads --from-json ~/Downloads/threads-cookies.json
~/.agents/skills/netsearch/scripts/netsearch auth reddit --from-json ~/Downloads/reddit-cookies.json
```

Environment variables (`TWITTER_COOKIES` / `X_COOKIES`, `THREADS_SESSION_COOKIE`, `NETSEARCH_HOME`, `NETSEARCH_CACHE_DIR`, `NETSEARCH_NO_CACHE=1`) are also supported for servers/CI.

## Quick Usage

```sh
NS=~/.agents/skills/netsearch/scripts/netsearch

# X
$NS x search "openai" --limit 10 --product Latest
$NS x users "vtuber" --limit 5
$NS x profile elonmusk
$NS x replies https://x.com/user/status/1234567890 --limit 30

# Threads (batches multiple queries in 1 Chromium launch)
$NS threads search "vtuber" "wotagei" --limit 5
$NS threads profile openai --limit 10
$NS threads replies https://www.threads.com/@user/post/ABC123

# Reddit (keyless, strictly read-only)
$NS reddit search "ollama" -s LocalLLaMA --limit 10
$NS reddit subreddits llama --limit 10
$NS reddit comments https://www.reddit.com/r/LocalLLaMA/comments/abc123/... --limit 100
$NS reddit more id1,id2,id3
```

## License

MIT
