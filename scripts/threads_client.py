"""Strictly read-only Meta Threads client via Playwright headless Chromium.

Reads optional THREADS_SESSION_COOKIE from env or <NETSEARCH_HOME>/threads.env.
Fixes two upstream crawler bugs:
- Single-word keyword queries are NOT hijacked as @username lookups (use `@user` explicitly).
- Logged-in search results & replies are extracted from BOTH intercepted GraphQL AND
  embedded `<script type="application/json">` Relay payloads (`thread_items` / `reply_threads`).
Supports batching multiple queries in a single browser launch to eliminate cold-start overhead.
"""
from __future__ import annotations

import json
import re
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from config import cache_get, cache_set, clean_text, config_dir, read_env_value

BASE_URL = "https://www.threads.com"
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5_0) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/127.0.0.0 Safari/537.36"
)


class ThreadsError(RuntimeError):
    pass


def env_path() -> Path:
    return config_dir() / "threads.env"


def has_deps() -> bool:
    try:
        import bs4  # noqa: F401
        import playwright  # noqa: F401
        return True
    except ImportError:
        return False


def load_cookie_string() -> str:
    return read_env_value(env_path(), ("THREADS_SESSION_COOKIE",))


def _build_cookies(raw: str) -> list[dict[str, str]]:
    if not raw:
        return []
    ignored = {"path", "domain", "expires", "max-age", "secure", "httponly", "samesite"}
    pairs: list[tuple[str, str]] = []
    if raw.strip().startswith("["):
        try:
            for item in json.loads(raw):
                if isinstance(item, dict) and item.get("name") and item.get("value"):
                    pairs.append((str(item["name"]).strip(), str(item["value"]).strip()))
        except ValueError:
            pass
    else:
        for part in raw.split(";"):
            part = part.strip()
            if "=" not in part:
                continue
            k, v = part.split("=", 1)
            if k.strip().lower() not in ignored:
                pairs.append((k.strip(), v.strip()))
    cookies: list[dict[str, str]] = []
    for k, v in pairs:
        for dom in (".threads.com", ".threads.net"):
            cookies.append({"name": k, "value": v, "domain": dom, "path": "/"})
    return cookies


def _ts_iso(taken_at: Any) -> str | None:
    if not taken_at:
        return None
    try:
        return datetime.fromtimestamp(float(taken_at), tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    except (ValueError, OSError, OverflowError):
        return None


def _parse_post(post: dict[str, Any], include_media: bool = False) -> dict[str, Any] | None:
    if not isinstance(post, dict):
        return None
    user = post.get("user") or {}
    handle = user.get("username")
    code = post.get("code")
    pid = str(post.get("pk") or post.get("id") or "")
    caption = post.get("caption")
    text = caption.get("text") if isinstance(caption, dict) else (caption if isinstance(caption, str) else "")
    text = (text or "").strip()
    if not pid and not text:
        return None
    # Skip hollow placeholder nodes (no text and no engagement stats)
    if not text and post.get("like_count") is None:
        return None
    tpai = post.get("text_post_app_info") or {}
    url = (
        f"https://www.threads.com/@{handle}/post/{code}"
        if handle and code
        else (f"https://www.threads.com/t/{pid}" if pid else None)
    )
    out: dict[str, Any] = {
        "id": pid or code,
        "code": code,
        "author": handle,
        "name": user.get("full_name"),
        "published_at": _ts_iso(post.get("taken_at")),
        "text": text,
        "likes": post.get("like_count"),
        "replies": tpai.get("direct_reply_count"),
        "quotes": tpai.get("quote_count"),
        "reposts": tpai.get("repost_count"),
        "reply_to": tpai.get("reply_to_author", {}).get("username")
        if isinstance(tpai.get("reply_to_author"), dict)
        else None,
        "url": url,
    }
    if include_media:
        media: list[str] = []
        iv = (post.get("image_versions2") or {}).get("candidates") or []
        if iv and iv[0].get("url"):
            media.append(iv[0]["url"])
        for c in post.get("carousel_media") or []:
            civ = (c.get("image_versions2") or {}).get("candidates") or []
            if civ and civ[0].get("url"):
                media.append(civ[0]["url"])
        vv = post.get("video_versions") or []
        if vv and vv[0].get("url"):
            media.append(vv[0]["url"])
        if media:
            out["media"] = media
    return out


def _collect_thread_items(
    node: Any, out: list[dict[str, Any]], seen: set[str], limit: int, include_media: bool
) -> None:
    if len(out) >= limit:
        return
    if isinstance(node, dict):
        # Direct post object (used on post/reply pages & modern Relay payloads)
        if (
            "text_post_app_info" in node
            and isinstance(node.get("user"), dict)
            and (node.get("pk") or node.get("id") or node.get("code"))
        ):
            parsed = _parse_post(node, include_media=include_media)
            if parsed and parsed["id"] not in seen:
                seen.add(parsed["id"])
                out.append(parsed)
                if len(out) >= limit:
                    return
        items = node.get("thread_items")
        if isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and isinstance(it.get("post"), dict):
                    parsed = _parse_post(it["post"], include_media=include_media)
                    if parsed and parsed["id"] not in seen:
                        seen.add(parsed["id"])
                        out.append(parsed)
                        if len(out) >= limit:
                            return
        for v in node.values():
            _collect_thread_items(v, out, seen, limit, include_media)
            if len(out) >= limit:
                return
    elif isinstance(node, list):
        for v in node:
            _collect_thread_items(v, out, seen, limit, include_media)
            if len(out) >= limit:
                return


def _extract_posts_from_payloads(
    html: str, gql_bodies: list[Any], limit: int, include_media: bool = False
) -> list[dict[str, Any]]:
    from bs4 import BeautifulSoup

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    if html:
        soup = BeautifulSoup(html, "html.parser")
        for sc in soup.find_all("script", {"type": "application/json"}):
            txt = sc.string or ""
            if "text_post_app_info" not in txt and "thread_items" not in txt:
                continue
            try:
                _collect_thread_items(json.loads(txt), out, seen, limit, include_media)
            except (ValueError, TypeError):
                continue
            if len(out) >= limit:
                return out[:limit]
    for body in gql_bodies:
        _collect_thread_items(body, out, seen, limit, include_media)
        if len(out) >= limit:
            return out[:limit]
    return out[:limit]


def _extract_profile(html: str, gql_bodies: list[Any], handle: str) -> dict[str, Any] | None:
    from bs4 import BeautifulSoup

    target = handle.lstrip("@").strip().lower()
    found: dict[str, Any] | None = None

    def _walk(node: Any) -> None:
        nonlocal found
        if found is not None:
            return
        if isinstance(node, dict):
            un = node.get("username")
            if isinstance(un, str) and un.lower() == target and (
                "follower_count" in node or "biography" in node or "full_name" in node
            ):
                if "follower_count" in node or "biography" in node:
                    found = {
                        "handle": un,
                        "name": node.get("full_name"),
                        "bio": clean_text(node.get("biography"), 400),
                        "followers": node.get("follower_count"),
                        "following": node.get("following_count"),
                        "verified": node.get("is_verified"),
                        "private": node.get("is_private"),
                        "url": f"https://www.threads.com/@{un}",
                    }
                    return
            for v in node.values():
                _walk(v)
        elif isinstance(node, list):
            for v in node:
                _walk(v)

    for b in gql_bodies:
        _walk(b)
    if found is None and html:
        soup = BeautifulSoup(html, "html.parser")
        for sc in soup.find_all("script", {"type": "application/json"}):
            txt = sc.string or ""
            if target not in txt.lower() or "follower_count" not in txt:
                continue
            try:
                _walk(json.loads(txt))
            except (ValueError, TypeError):
                continue
            if found:
                break
    return found


def _normalize_post_url(ref: str) -> str:
    s = (ref or "").strip()
    if s.startswith("http://") or s.startswith("https://"):
        return s.replace("threads.net", "threads.com")
    if re.fullmatch(r"\d+", s):
        return f"{BASE_URL}/t/{s}"
    return f"{BASE_URL}/post/{s}"


def _open_and_capture(page: Any, url: str, scroll_rounds: int = 0, wait_ms: int = 4500) -> tuple[str, list[Any]]:
    gql_bodies: list[Any] = []

    def _on_res(res: Any) -> None:
        if "graphql" in res.url:
            try:
                gql_bodies.append(res.json())
            except Exception:
                pass

    page.on("response", _on_res)
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        page.wait_for_timeout(wait_ms)
        for _ in range(scroll_rounds):
            page.mouse.wheel(0, 2600)
            page.wait_for_timeout(1500)
        html = page.content()
    finally:
        try:
            page.remove_listener("response", _on_res)
        except Exception:
            pass
    return html, gql_bodies


def _with_browser(fn):
    if not has_deps():
        raise ThreadsError("Missing Threads dependencies. Run: netsearch.py setup --threads")
    from playwright.sync_api import sync_playwright

    raw = load_cookie_string()
    cookies = _build_cookies(raw)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        try:
            ctx = browser.new_context(user_agent=UA)
            if cookies:
                ctx.add_cookies(cookies)
            page = ctx.new_page()
            return fn(page, bool(cookies))
        finally:
            try:
                browser.close()
            except Exception:
                pass


def search_batch(queries: list[str], limit: int = 10, include_media: bool = False) -> dict[str, Any]:
    clean_queries = [q.strip() for q in queries if q.strip()]
    if not clean_queries:
        raise ThreadsError("Provide at least one search query.")

    def _run(page: Any, has_cookie: bool) -> dict[str, Any]:
        results: dict[str, Any] = {}
        for idx, q in enumerate(clean_queries):
            ckey = f"threads:search:{q}:{limit}:{include_media}"
            cached = cache_get(ckey, ttl_seconds=180)
            if cached is not None:
                results[q] = cached
                continue
            if idx > 0:
                time.sleep(1.5)
            # Explicit @handle or from:handle redirects to profile feed
            m = re.match(r"^(?:@|from:@?)([A-Za-z0-9_.]+)$", q, re.I)
            if m:
                handle = m.group(1)
                url = f"{BASE_URL}/@{handle}"
            else:
                url = f"{BASE_URL}/search?q={urllib.parse.quote(q)}"
            scrolls = 1 if limit > 12 else 0
            html, gql = _open_and_capture(page, url, scroll_rounds=scrolls)
            items = _extract_posts_from_payloads(html, gql, limit, include_media=include_media)
            entry = {
                "query": q,
                "count": len(items),
                "items": items,
            }
            if not items and not has_cookie and not m:
                entry["note"] = "No results. Keyword search on Threads requires THREADS_SESSION_COOKIE (run: netsearch.py auth threads)."
            cache_set(ckey, entry)
            results[q] = entry
        return {"source": "threads", "authenticated": has_cookie, "results": results}

    return _with_browser(_run)


def get_profile(handle: str, include_posts: bool = True, limit: int = 10, include_media: bool = False) -> dict[str, Any]:
    name = handle.lstrip("@").strip()

    def _run(page: Any, has_cookie: bool) -> dict[str, Any]:
        url = f"{BASE_URL}/@{name}"
        scrolls = 1 if include_posts and limit > 12 else 0
        html, gql = _open_and_capture(page, url, scroll_rounds=scrolls)
        profile = _extract_profile(html, gql, name)
        out: dict[str, Any] = {
            "source": "threads",
            "authenticated": has_cookie,
            "handle": name,
            "profile": profile,
        }
        if include_posts:
            out["posts"] = _extract_posts_from_payloads(html, gql, limit, include_media=include_media)
        return out

    return _with_browser(_run)


def get_thread(ref: str, include_replies: bool = True, limit: int = 30, include_media: bool = False) -> dict[str, Any]:
    url = _normalize_post_url(ref)

    def _run(page: Any, has_cookie: bool) -> dict[str, Any]:
        scrolls = 1 if include_replies and limit > 15 else 0
        html, gql = _open_and_capture(page, url, scroll_rounds=scrolls)
        posts = _extract_posts_from_payloads(html, gql, limit + 1, include_media=include_media)
        root = posts[0] if posts else None
        replies = posts[1 : limit + 1] if len(posts) > 1 else []
        return {
            "source": "threads",
            "authenticated": has_cookie,
            "url": url,
            "root": root,
            "reply_count": len(replies),
            "replies": replies if include_replies else [],
        }

    return _with_browser(_run)


def format_search_text(data: dict[str, Any]) -> str:
    lines = [f"### Threads (authenticated={data.get('authenticated')})"]
    for q, entry in (data.get("results") or {}).items():
        lines.append(f"\n#### query={q!r} — {entry.get('count', 0)} items")
        if entry.get("note"):
            lines.append(f"NOTE: {entry['note']}")
        for it in entry.get("items") or []:
            lines.append(
                f"- @{it.get('author')} ({it.get('id')}) [{it.get('published_at') or ''} | "
                f"♥{it.get('likes')} 💬{it.get('replies')}]: {clean_text(it.get('text'), 400)}\n  {it.get('url')}"
            )
            if it.get("media"):
                lines.append(f"  media: {', '.join(it['media'][:3])}")
    return "\n".join(lines)


def format_thread_text(data: dict[str, Any]) -> str:
    lines = [f"### Threads Post ({data.get('url')})"]
    root = data.get("root")
    if root:
        lines.append(
            f"ROOT @{root.get('author')} ({root.get('id')}) [♥{root.get('likes')} 💬{root.get('replies')}]: "
            f"{clean_text(root.get('text'), 800)}"
        )
    if data.get("replies"):
        lines.append(f"\n--- replies ({data.get('reply_count', 0)}) ---")
        for r in data["replies"]:
            lines.append(
                f"- @{r.get('author')} ({r.get('id')}) [♥{r.get('likes')} 💬{r.get('replies')}]: "
                f"{clean_text(r.get('text'), 400)}"
            )
    return "\n".join(lines)
