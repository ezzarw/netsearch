---
name: netsearch
description: >
  Self-contained, strictly read-only deep social and web search across X, Threads, and Reddit
  via bundled cross-OS CLI scripts (no MCP setup required), paired with websearch/webfetch as
  triangulation backbone. Use whenever the user asks to research topics, opinions, discussions,
  drama, releases, troubleshooting, or live sentiment across social media and the web
  ("netsearch", "cari di medsos", "cek X/Reddit/Threads", "deep search"). Enforces multi-round
  recursive reading, circuit-breaking, parallel/swarm fan-out, and cross-platform validation
  before concluding.
---

# NetSearch — Self-Contained Recursive Social & Web DeepSearch

Strictly **read-only** deep research powered by bundled CLI scripts inside this skill directory (no MCP servers needed). Works across OpenCode, Claude Code, Codex, Antigravity, and other agents on Linux, macOS, Windows, and headless servers.

Set `NS` to the runner inside **this skill's base directory**:
- POSIX (Linux/macOS): `<skill_dir>/scripts/netsearch` (uses skill `.venv` automatically, else `python3`)
- Windows / explicit: `python <skill_dir>/scripts/netsearch.py` (or `<skill_dir>/.venv/Scripts/python.exe`)

---

## 1. Capability Check (`doctor`) & One-Time Setup

Run `doctor` first (takes <0.2s, zero network calls):
```sh
$NS doctor --json
```

- **`reddit` & public `x` (`tweet`, `thread`, `replies`, `timeline`)** work immediately with **Python stdlib only** — zero installs, zero cookies.
- If `x_graphql_search` or `threads_crawler` reports missing dependencies, install them locally inside the skill `.venv`:
  ```sh
  $NS setup --all        # or --x / --threads individually
  ```
- If cookies are missing (optional — enables X keyword/user search, Threads keyword search, and live global Reddit search):
  ```sh
  $NS auth x             # interactive hidden prompt (or --from-json <cookie_export.json>)
  $NS auth threads       # interactive hidden prompt (or --from-json <cookie_export.json>)
  $NS auth reddit        # interactive hidden prompt (or --from-json <cookie_export.json>)
  ```
- **Never abort research** if one platform lacks cookies or deps — degrade cleanly using the remaining commands + `websearch`/`webfetch`.
- Secrets live in OS-aware config dir (`$NETSEARCH_HOME`, `~/.config/netsearch/`, or `%APPDATA%\netsearch\`), mode `600`, never inside the skill repo.

---

## 2. CLI Reference (Strictly Read-Only, Token-Efficient)

Default output is compact text without bloated CDN image URLs. Add `--json` for structured JSON or `--media` to include media URLs.

### X (Twitter)
```sh
$NS x search "<query>" --limit 15 --product Latest|Top
$NS x users "<query>" --limit 10
$NS x profile <handle>
$NS x timeline <handle> --limit 15
$NS x tweet <url_or_id>
$NS x thread <url_or_id>
$NS x replies <url_or_id> --limit 30
$NS x followers <handle> --limit 20
$NS x following <handle> --limit 20
$NS x trends --woeid 1
```

### Threads (Meta)
```sh
# Pass multiple queries in ONE call to avoid repeated browser cold-starts
$NS threads search "query 1" "query 2" "query 3" --limit 10
$NS threads profile <handle> --limit 10
$NS threads thread <url_or_id> --limit 30
$NS threads replies <url_or_id> --limit 30
```

### Reddit (Live Cookie + Keyless Arctic Shift Fallback)
```sh
$NS reddit search "<query>" --limit 15 --sort relevance|new|top --time all|year|month|week|day  # -s <subreddit> optional with cookie
$NS reddit browse <subreddit> --sort hot|new|top|rising|controversial --limit 15
$NS reddit subreddits <prefix> --limit 15
$NS reddit subreddit <subreddit>
$NS reddit rules <subreddit>
$NS reddit post <id_or_url>
$NS reddit comments <id_or_url> --sort best|top|new|controversial --limit 100
$NS reddit more <id1,id2,...> --post <post_id>
$NS reddit user <username>
$NS reddit user-posts <username> --limit 15
$NS reddit user-comments <username> --limit 15
```

---

## 3. Adaptive Swarm & Parallel Fan-Out

If **Swarm tools** (`swarm_*` / `swarmmail_*`) or parallel **`subagent` (`explorer`)** spawning are available, **maximize them** instead of researching sequentially:
- **Lane 1 (X):** `x search` (multiple phrasings) + `x users` + `x timeline` + recursive `x thread` / `x replies`.
- **Lane 2 (Threads):** batched `threads search "q1" "q2" "q3"` + `threads profile` + recursive `threads replies`.
- **Lane 3 (Reddit):** `websearch` (`site:reddit.com`) + `reddit comments` + `reddit more` + `reddit search` on targeted/smaller subs.
- **Lane 4 (Web & Validation):** `websearch` + `webfetch` on primary docs, changelogs, wikis, and adversarial counter-claims.

When acting as Swarm coordinator: reject shallow single-query summaries and send workers back for a second validation pass with reformulated queries before synthesizing.
If neither Swarm nor `subagent` is present: batch independent CLI calls in parallel shell commands (or `& ... wait` / `Promise.allSettled`) without wasting turns.

---

## 4. Recursive DeepSearch Loop & Fallback Ladders

**Rule #1: Empty search / timeout / 404 ≠ nothing exists.** Never stop after 1–2 calls.
**Rule #2: Circuit Breaker.** If an endpoint fails with auth/cookie error, `503`, or repeated timeout, **stop retrying that exact endpoint for the session** and switch immediately to its fallback ladder.

### Phase A — Multi-Angle Discovery (Round 1)
Run **3–5 varied queries** across platforms simultaneously (exact terms, synonyms, slang, `#hashtags`, English + local language, plus `websearch` seeds).

- **X Fallback Ladder:**
  1. Authenticated `x search` / `x users` / `x profile` / `x timeline` (supports `from:`, `to:`, `#tag`, `Latest`/`Top`).
  2. If unauthenticated or blocked → `websearch` (`site:x.com`, `site:twstalker.com`, `site:xcancel.com`) to grab Tweet IDs/handles → read full content & conversations with stdlib `x tweet`, `x thread`, `x replies` (no cookie needed).
- **Threads Fallback Ladder:**
  1. Batched `threads search "q1" "q2" "q3"` (uses `THREADS_SESSION_COOKIE` when present).
  2. If empty/unauthenticated → `websearch` (`site:threads.net OR site:threads.com`) → read handles/posts directly with `threads profile`, `threads thread`, and `threads replies`.
- **Reddit Fallback Ladder:**
  1. If `reddit_live_cookie` is active → use global `$NS reddit search "<query>"` directly, `$NS reddit browse --sort hot|top|new`, and live `$NS reddit comments <url_or_id>` (zero Arctic Shift lag/outages).
  2. If keyless (no cookie) → avoid slow Arctic Shift scans on large subreddits; find exact `post_id` URLs via `websearch` (`site:reddit.com/r/... <query>`), then pull comments via `reddit comments <url_or_id>`, or use `reddit subreddits` + `reddit search -s <subreddit>`.
  3. On timeout or archive outage → **do NOT treat timeout as empty**; fetch the thread URL with `webfetch`.

### Phase B — Recursive Branch Drilling (Rounds 2–3+)
Never summarize from headlines or top-level posts alone:
- **X:** For every high-signal tweet → `x thread` + `x replies <id> --limit 50`. Follow quoted tweets or active reply IDs recursively with `x replies` / `x tweet`, and inspect key commenters with `x timeline`.
- **Threads:** For every high-signal post → `threads replies <url_or_id>`. Drill into replies that raise corrections or new leads with `threads replies <reply_id>` and `threads profile <handle>`.
- **Reddit:** For every high-signal thread → `reddit comments <url_or_id> --limit 100`. Whenever `more_ids` appears under important branches, expand them via `reddit more <id1,id2,...>`. Check `reddit user-posts` / `reddit user-comments` when an author makes major claims.

### Phase C — Mandatory Validation Loop (Before Concluding)
Before writing the final answer, **force at least 1 extra verification round**:
1. Identify your tentative thesis, dates/status claims, and single-source assertions.
2. Run **fresh, differently-worded queries** across X, Threads, Reddit, and `websearch` hunting for:
   - **Counter-evidence / updates / hiatus / corrections** (`"<topic> update"`, `"<topic> issue"`, `"<topic> broken"`, `"<topic> debunked"`, `"<topic> vs"`).
   - **Cross-platform corroboration** (verify X/Threads claims against Reddit threads or primary `webfetch` sources).
3. Conclude only after findings are corroborated or contradictions are explicitly mapped out.

---

## 5. Output Discipline

- Synthesize **only** from fetched posts, replies, comments, and pages — never invent handles, IDs, URLs, or quotes.
- Cite sources clearly (`@handle`, `r/subreddit`, URL/ID).
- Call out platform gaps honestly (e.g., which data came from `websearch`/`webfetch` vs direct X/Threads/Reddit reads, or if Arctic Shift scores lagged).
- Separate **consensus**, **counter-views**, and **unverified claims**.
