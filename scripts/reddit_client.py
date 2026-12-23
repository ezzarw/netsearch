"""Strictly read-only Reddit client.

Dual backend:
1. Primary (live): `old.reddit.com` JSON/HTML with session cookie (`REDDIT_SESSION_COOKIE`
   in env or `<NETSEARCH_HOME>/reddit.env`). Supports GLOBAL search, true hot/top/new/rising
   ranking, live scores, and real-time nested comment trees — stdlib only, zero Playwright.
2. Fallback (keyless): Arctic Shift archive (`arctic-shift.photon-reddit.com/api`).
   Keyword search requires a subreddit; scores lag; timeout != empty.
"""
from __future__ import annotations

import html as _html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from config import cache_get, cache_set, clean_text, config_dir, log, read_env_value

ARCTIC_BASE = "https://arctic-shift.photon-reddit.com/api"
OLD_BASE = "https://old.reddit.com"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 25


class RedditError(RuntimeError):
    pass


def env_path() -> Path:
    return config_dir() / "reddit.env"


def load_cookie_string() -> str:
    raw = read_env_value(env_path(), ("REDDIT_SESSION_COOKIE", "REDDIT_COOKIES"))
    if not raw:
        return ""
    if raw.startswith("["):
        try:
            items = json.loads(raw)
            parts = [
                f"{i['name']}={i['value']}"
                for i in items
                if isinstance(i, dict) and i.get("name") and i.get("value") is not None
            ]
            return "; ".join(parts)
        except ValueError:
            return ""
    return raw


def has_live_cookie() -> bool:
    c = load_cookie_string()
    return ("reddit_session=" in c) or ("token_v2=" in c)


def _normalize_sub(sub: str) -> str:
    s = re.sub(r"^/?r/", "", (sub or "").strip(), flags=re.I).strip("/")
    if not s or not re.fullmatch(r"[A-Za-z0-9_]+", s):
        raise RedditError(f"Invalid subreddit name: {sub!r} (single subreddit only, no r/ or +)")
    return s


def _normalize_user(user: str) -> str:
    u = re.sub(r"^/?(?:u|user)/", "", (user or "").strip(), flags=re.I).strip("/")
    if not u or not re.fullmatch(r"[A-Za-z0-9_-]+", u):
        raise RedditError(f"Invalid username: {user!r}")
    return u


def _normalize_id(raw: str) -> str:
    s = (raw or "").strip()
    m = re.search(r"/comments/([A-Za-z0-9]+)", s)
    if m:
        return m.group(1)
    s = re.sub(r"^t[13]_", "", s)
    if not re.fullmatch(r"[A-Za-z0-9]+", s):
        raise RedditError(f"Invalid Reddit ID or URL: {raw!r}")
    return s


def _live_get(url: str, accept: str = "application/json", ttl: int = 90) -> str:
    cookie = load_cookie_string()
    if not cookie:
        raise RedditError("No Reddit session cookie configured.")
    cached = cache_get("reddit_live:" + url, ttl)
    if cached is not None:
        return str(cached)
    req = urllib.request.Request(
        url,
        headers={
            "Cookie": cookie,
            "User-Agent": UA,
            "Accept": accept,
            "Accept-Language": "en-US,en;q=0.9",
        },
    )
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                text = resp.read().decode("utf-8", "replace")
            cache_set("reddit_live:" + url, text)
            return text
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 502, 503, 504) and attempt == 0:
                time.sleep(2.0)
                last_exc = exc
                continue
            raise RedditError(f"Reddit live HTTP {exc.code} for {url}") from exc
        except Exception as exc:
            if attempt == 0:
                time.sleep(1.5)
                last_exc = exc
                continue
            raise RedditError(f"Reddit live error ({type(exc).__name__}): {exc}") from exc
    raise RedditError(f"Reddit live request failed: {last_exc}")


def _live_json(url: str, ttl: int = 90) -> Any:
    text = _live_get(url, accept="application/json", ttl=ttl)
    try:
        return json.loads(text)
    except ValueError as exc:
        raise RedditError("Reddit returned non-JSON (cookie may be expired or blocked).") from exc


def _arctic_get(path: str, params: dict[str, Any], ttl: int = 120, retried: bool = False) -> Any:
    clean_params = {k: str(v) for k, v in params.items() if v is not None and v != ""}
    url = f"{ARCTIC_BASE}{path}?{urllib.parse.urlencode(clean_params)}"
    cached = cache_get("reddit:" + url, ttl)
    if cached is not None:
        return cached
    req = urllib.request.Request(url, headers={"User-Agent": "netsearch-cli/1.0", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            status = resp.status
            body = resp.read().decode("utf-8", "replace")
            reset = resp.headers.get("X-RateLimit-Reset")
    except urllib.error.HTTPError as exc:
        status = exc.code
        body = exc.read().decode("utf-8", "replace")
        reset = exc.headers.get("X-RateLimit-Reset") if exc.headers else None
    except Exception as exc:
        if not retried:
            time.sleep(2.5)
            return _arctic_get(path, params, ttl=ttl, retried=True)
        raise RedditError(f"Arctic Shift request failed ({type(exc).__name__}): {exc}") from exc

    try:
        payload = json.loads(body)
    except ValueError:
        payload = {"data": None, "error": f"HTTP {status}"}

    err = payload.get("error") if isinstance(payload, dict) else None
    if status < 200 or status >= 300 or err or (isinstance(payload, dict) and payload.get("data") is None):
        detail = str(err or f"HTTP {status}")[:200]
        if status == 429 or re.search(r"timeout|timed out", detail, re.I):
            if not retried:
                wait = min(max(int(reset), 1), 10) if reset and reset.strip().isdigit() else 3.0
                time.sleep(wait)
                return _arctic_get(path, params, ttl=ttl, retried=True)
            raise RedditError(
                f"Arctic Shift throttled/timed out ({detail}). Timeout != empty; retry or use websearch site:reddit.com."
            )
        raise RedditError(f"Arctic Shift error: {detail}")

    data = payload.get("data") if isinstance(payload, dict) else payload
    cache_set("reddit:" + url, data)
    return data


_TIME_OFFSETS = {"hour": "1hour", "day": "1d", "week": "7d", "month": "30d", "year": "365d"}


def _fmt_post(p: dict[str, Any], include_body: bool = False) -> dict[str, Any]:
    permalink = p.get("permalink") or ""
    url = f"https://www.reddit.com{permalink}" if permalink.startswith("/") else (p.get("url") or "")
    out: dict[str, Any] = {
        "id": p.get("id"),
        "subreddit": p.get("subreddit"),
        "title": p.get("title"),
        "author": p.get("author"),
        "created_utc": p.get("created_utc"),
        "score": p.get("score"),
        "num_comments": p.get("num_comments"),
        "url": url,
    }
    if p.get("url") and p.get("url") != url and not p.get("is_self"):
        out["link"] = p.get("url")
    body = (p.get("selftext") or "").strip()
    if body:
        out["body"] = body if include_body else clean_text(body, 400)
    return out


def _parse_comment_tree(nodes: list[Any], depth: int = 0) -> tuple[list[dict[str, Any]], list[str]]:
    comments: list[dict[str, Any]] = []
    more_ids: list[str] = []
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        kind = node.get("kind")
        data = node.get("data") or {}
        if kind == "more":
            for cid in data.get("children") or []:
                if isinstance(cid, str) and cid not in more_ids:
                    more_ids.append(cid)
            continue
        if kind != "t1" and "body" not in data:
            continue
        item: dict[str, Any] = {
            "id": data.get("id"),
            "author": data.get("author"),
            "score": data.get("score"),
            "created_utc": data.get("created_utc"),
            "depth": depth,
            "body": (data.get("body") or "").strip(),
        }
        replies = data.get("replies")
        children: list[dict[str, Any]] = []
        if isinstance(replies, dict):
            c_nodes = (replies.get("data") or {}).get("children") or []
            children, sub_more = _parse_comment_tree(c_nodes, depth + 1)
            more_ids.extend(m for m in sub_more if m not in more_ids)
        if children:
            item["replies"] = children
        comments.append(item)
    return comments, more_ids


def _parse_old_search_html(html: str, limit: int) -> tuple[list[dict[str, Any]], str | None]:
    parts = re.split(r'(<div[^>]*class="[^"]*\bsearch-result-link\b[^"]*"[^>]*>)', html)
    items: list[dict[str, Any]] = []
    for i in range(1, len(parts) - 1, 2):
        open_tag, blk = parts[i], parts[i + 1]
        fn_m = re.search(r'data-fullname="t3_([A-Za-z0-9]+)"', open_tag)
        title_m = re.search(r'class="search-title[^"]*"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', blk, re.S)
        if not title_m:
            title_m = re.search(r'href="([^"]+)"[^>]*class="search-title[^"]*"[^>]*>(.*?)</a>', blk, re.S)
        if not fn_m or not title_m:
            continue
        pid = fn_m.group(1)
        href = _html.unescape(title_m.group(1)).replace("old.reddit.com", "www.reddit.com")
        title = _html.unescape(re.sub(r"<[^>]+>", "", title_m.group(2))).strip()
        sub_m = re.search(r'class="search-subreddit-link[^"]*"[^>]*>(?:r/)?([^<]+)</a>', blk)
        auth_m = re.search(r'class="author[^"]*"[^>]*>([^<]+)</a>', blk)
        score_m = re.search(r'class="search-score[^"]*"[^>]*>([\d,]+)\s+point', blk)
        comm_m = re.search(r'class="search-comments[^"]*"[^>]*>([\d,]+)\s+comment', blk)
        time_m = re.search(r'<time[^>]*datetime="([^"]+)"', blk)
        items.append(
            {
                "id": pid,
                "subreddit": _html.unescape(sub_m.group(1)).strip() if sub_m else None,
                "title": title,
                "author": _html.unescape(auth_m.group(1)).strip() if auth_m else None,
                "score": int(score_m.group(1).replace(",", "")) if score_m else None,
                "num_comments": int(comm_m.group(1).replace(",", "")) if comm_m else None,
                "created_at": time_m.group(1) if time_m else None,
                "url": href,
            }
        )
        if len(items) >= limit:
            break
    next_m = re.search(r'rel="nofollow next"[^>]*href="[^"]*after=(t3_[A-Za-z0-9]+)', html)
    return items, (next_m.group(1) if next_m else None)


def search_posts(
    query: str,
    subreddit: str = "",
    limit: int = 15,
    time_filter: str = "all",
    sort: str = "relevance",
    after: str = "",
) -> dict[str, Any]:
    size = max(1, min(100, int(limit)))
    sub = _normalize_sub(subreddit) if subreddit else ""
    if has_live_cookie():
        try:
            params: dict[str, str] = {"q": query, "sort": sort, "t": time_filter, "include_over_18": "on"}
            if sub:
                params["restrict_sr"] = "on"
                url = f"{OLD_BASE}/r/{sub}/search?{urllib.parse.urlencode(params)}"
            else:
                url = f"{OLD_BASE}/search?{urllib.parse.urlencode(params)}"
            if after and after.startswith("t3_"):
                url += f"&after={urllib.parse.quote(after)}"
            html = _live_get(url, accept="text/html,application/xhtml+xml", ttl=90)
            items, nxt = _parse_old_search_html(html, size)
            return {
                "source": "reddit_live",
                "subreddit": sub or None,
                "query": query,
                "count": len(items),
                "items": items,
                "after": nxt,
            }
        except Exception as exc:
            log(f"Reddit live search failed ({exc}), falling back to Arctic Shift")

    if not sub:
        raise RedditError(
            "Global Reddit search needs REDDIT_SESSION_COOKIE (run: netsearch.py auth reddit). "
            "Without cookie, pass -s <subreddit> for Arctic Shift."
        )
    params_a: dict[str, Any] = {"subreddit": sub, "query": query, "sort": "desc", "limit": size}
    if time_filter in _TIME_OFFSETS:
        params_a["after"] = _TIME_OFFSETS[time_filter]
    if after and not after.startswith("t3_"):
        params_a["before"] = after
    rows = _arctic_get("/posts/search", params_a, ttl=180) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= size and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "subreddit": sub, "query": query, "count": len(items), "items": items, "after": nxt}


def browse_subreddit(
    subreddit: str, limit: int = 15, sort: str = "hot", time_filter: str = "week", after: str = ""
) -> dict[str, Any]:
    sub = _normalize_sub(subreddit)
    size = max(1, min(100, int(limit)))
    if has_live_cookie():
        try:
            s = sort if sort in ("hot", "new", "top", "rising", "controversial") else "hot"
            params: dict[str, str] = {"limit": str(size), "raw_json": "1"}
            if s in ("top", "controversial"):
                params["t"] = time_filter
            if after and after.startswith("t3_"):
                params["after"] = after
            cookie = load_cookie_string()
            tok_m = re.search(r"token_v2=([^;\s]+)", cookie)
            data = None
            if tok_m:
                oauth_url = f"https://oauth.reddit.com/r/{sub}/{s}?{urllib.parse.urlencode(params)}"
                req = urllib.request.Request(
                    oauth_url,
                    headers={"Authorization": f"Bearer {tok_m.group(1)}", "User-Agent": UA, "Accept": "application/json"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                        data = json.loads(resp.read().decode("utf-8", "replace"))
                except Exception:
                    data = None
            if data is None:
                data = _live_json(f"{OLD_BASE}/r/{sub}.json?{urllib.parse.urlencode(params)}", ttl=90)
            children = (data.get("data") or {}).get("children") or []
            items = [_fmt_post(c["data"]) for c in children if isinstance(c, dict) and isinstance(c.get("data"), dict)]
            return {
                "source": "reddit_live",
                "subreddit": sub,
                "sort": s,
                "count": len(items[:size]),
                "items": items[:size],
                "after": (data.get("data") or {}).get("after"),
            }
        except Exception as exc:
            log(f"Reddit live browse failed ({exc}), falling back to Arctic Shift")

    params_a: dict[str, Any] = {"subreddit": sub, "sort": "desc", "limit": size}
    if after and not after.startswith("t3_"):
        params_a["before"] = after
    rows = _arctic_get("/posts/search", params_a, ttl=90) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= size and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "subreddit": sub, "count": len(items), "items": items, "after": nxt}


def search_subreddits(query: str, limit: int = 15) -> dict[str, Any]:
    size = max(1, min(100, int(limit)))
    if has_live_cookie():
        try:
            url = f"{OLD_BASE}/subreddits/search.json?{urllib.parse.urlencode({'q': query, 'limit': str(size), 'raw_json': '1'})}"
            data = _live_json(url, ttl=300)
            children = (data.get("data") or {}).get("children") or []
            items = [
                {
                    "name": c["data"].get("display_name"),
                    "subscribers": c["data"].get("subscribers"),
                    "title": clean_text(c["data"].get("title"), 100),
                    "description": clean_text(c["data"].get("public_description"), 180),
                }
                for c in children
                if isinstance(c, dict) and isinstance(c.get("data"), dict)
            ]
            return {"source": "reddit_live", "prefix": query, "count": len(items), "items": items}
        except Exception as exc:
            log(f"Reddit live subreddit search failed ({exc}), falling back to Arctic Shift")

    clean = re.sub(r"^/?r/", "", query.strip(), flags=re.I).strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_]+", clean):
        raise RedditError("Keyless subreddit prefix search accepts letters, digits, underscores only.")
    rows = _arctic_get("/subreddits/search", {"subreddit_prefix": clean, "limit": size}, ttl=300) or []
    items = [
        {
            "name": r.get("display_name"),
            "subscribers": r.get("subscribers"),
            "title": clean_text(r.get("title"), 100),
            "description": clean_text(r.get("public_description"), 180),
        }
        for r in rows
    ]
    return {"source": "arctic_shift", "prefix": clean, "count": len(items), "items": items}


def get_subreddit(subreddit: str) -> dict[str, Any]:
    sub = _normalize_sub(subreddit)
    if has_live_cookie():
        try:
            data = _live_json(f"{OLD_BASE}/r/{sub}/about.json?raw_json=1", ttl=300)
            r = data.get("data") or {}
            return {
                "source": "reddit_live",
                "name": r.get("display_name"),
                "title": r.get("title"),
                "subscribers": r.get("subscribers"),
                "active": r.get("accounts_active"),
                "description": clean_text(r.get("public_description"), 500),
                "created_utc": r.get("created_utc"),
                "over18": r.get("over18"),
            }
        except Exception as exc:
            log(f"Reddit live subreddit info failed ({exc}), falling back to Arctic Shift")

    rows = _arctic_get("/subreddits/search", {"subreddit": sub}, ttl=300) or []
    if not rows:
        raise RedditError(f"r/{sub} not found in Arctic Shift archive.")
    r = rows[0]
    return {
        "source": "arctic_shift",
        "name": r.get("display_name"),
        "title": r.get("title"),
        "subscribers": r.get("subscribers"),
        "description": clean_text(r.get("public_description"), 500),
        "created_utc": r.get("created_utc"),
        "over18": r.get("over18"),
    }


def get_rules(subreddit: str) -> dict[str, Any]:
    sub = _normalize_sub(subreddit)
    if has_live_cookie():
        try:
            data = _live_json(f"{OLD_BASE}/r/{sub}/about/rules.json?raw_json=1", ttl=600)
            rules = [
                {"name": rl.get("short_name"), "kind": rl.get("kind"), "description": clean_text(rl.get("description"), 240)}
                for rl in (data.get("rules") or [])
            ]
            return {"source": "reddit_live", "subreddit": sub, "rules": rules}
        except Exception as exc:
            log(f"Reddit live rules failed ({exc}), falling back to Arctic Shift")

    rows = _arctic_get("/subreddits/rules", {"subreddits": sub}, ttl=600) or []
    if not rows:
        raise RedditError(f"No rules for r/{sub} in Arctic Shift archive.")
    rules = [
        {"name": rl.get("short_name"), "kind": rl.get("kind"), "description": clean_text(rl.get("description"), 240)}
        for rl in (rows[0].get("rules") or [])
    ]
    return {"source": "arctic_shift", "subreddit": sub, "rules": rules}


def get_post(post_id: str) -> dict[str, Any]:
    pid = _normalize_id(post_id)
    if has_live_cookie():
        try:
            data = _live_json(f"{OLD_BASE}/comments/{pid}.json?limit=1&raw_json=1", ttl=90)
            p_raw = (((data[0].get("data") or {}).get("children") or [{}])[0].get("data") or {})
            out = _fmt_post(p_raw, include_body=True)
            out["source"] = "reddit_live"
            return out
        except Exception as exc:
            log(f"Reddit live post failed ({exc}), falling back to Arctic Shift")

    rows = _arctic_get("/posts/ids", {"ids": pid}, ttl=120) or []
    if not rows:
        raise RedditError(f"Post {pid} not found in Arctic Shift archive (may be brand new).")
    out = _fmt_post(rows[0], include_body=True)
    out["source"] = "arctic_shift"
    return out


def get_comments(post_id: str, limit: int = 100, sort: str = "best") -> dict[str, Any]:
    pid = _normalize_id(post_id)
    size = max(1, min(500, int(limit)))
    if has_live_cookie():
        try:
            s = sort if sort in ("best", "top", "new", "controversial", "old", "qa") else "best"
            url = f"{OLD_BASE}/comments/{pid}.json?{urllib.parse.urlencode({'limit': str(size), 'sort': s, 'raw_json': '1'})}"
            data = _live_json(url, ttl=60)
            p_raw = (((data[0].get("data") or {}).get("children") or [{}])[0].get("data") or {})
            c_nodes = ((data[1].get("data") or {}).get("children") or []) if len(data) > 1 else []
            comments, more_ids = _parse_comment_tree(c_nodes)
            return {
                "source": "reddit_live",
                "post": _fmt_post(p_raw, include_body=True),
                "comment_count": len(comments),
                "comments": comments,
                "more_ids": more_ids[:100],
            }
        except Exception as exc:
            log(f"Reddit live comments failed ({exc}), falling back to Arctic Shift")

    post = get_post(pid)
    raw_tree = _arctic_get("/comments/tree", {"link_id": f"t3_{pid}", "limit": size}, ttl=90) or []
    comments, more_ids = _parse_comment_tree(raw_tree)
    return {
        "source": "arctic_shift",
        "post": post,
        "comment_count": len(comments),
        "comments": comments,
        "more_ids": more_ids[:100],
    }


def get_more_comments(comment_ids: list[str], link_id: str = "") -> dict[str, Any]:
    ids = [_normalize_id(i) for i in comment_ids if i.strip()][:100]
    if not ids:
        raise RedditError("No valid comment IDs provided.")
    if has_live_cookie() and link_id:
        try:
            lid = f"t3_{_normalize_id(link_id)}"
            url = f"{OLD_BASE}/api/morechildren.json?{urllib.parse.urlencode({'api_type': 'json', 'link_id': lid, 'children': ','.join(ids), 'raw_json': '1'})}"
            data = _live_json(url, ttl=90)
            things = ((data.get("json") or {}).get("data") or {}).get("things") or []
            items = [
                {
                    "id": t["data"].get("id"),
                    "parent_id": t["data"].get("parent_id"),
                    "author": t["data"].get("author"),
                    "score": t["data"].get("score"),
                    "created_utc": t["data"].get("created_utc"),
                    "body": (t["data"].get("body") or "").strip(),
                }
                for t in things
                if isinstance(t, dict) and t.get("kind") == "t1" and isinstance(t.get("data"), dict)
            ]
            return {"source": "reddit_live", "count": len(items), "items": items}
        except Exception as exc:
            log(f"Reddit live morechildren failed ({exc}), falling back to Arctic Shift")

    rows = _arctic_get("/comments/ids", {"ids": ",".join(ids)}, ttl=120) or []
    items = [
        {
            "id": r.get("id"),
            "parent_id": r.get("parent_id"),
            "author": r.get("author"),
            "score": r.get("score"),
            "created_utc": r.get("created_utc"),
            "body": (r.get("body") or "").strip(),
        }
        for r in rows
    ]
    return {"source": "arctic_shift", "count": len(items), "items": items}


def get_user(username: str) -> dict[str, Any]:
    u = _normalize_user(username)
    if has_live_cookie():
        try:
            data = _live_json(f"{OLD_BASE}/user/{u}/about.json?raw_json=1", ttl=300)
            r = data.get("data") or {}
            return {
                "source": "reddit_live",
                "username": r.get("name") or u,
                "post_karma": r.get("link_karma"),
                "comment_karma": r.get("comment_karma"),
                "total_karma": r.get("total_karma"),
                "created_utc": r.get("created_utc"),
                "url": f"https://www.reddit.com/user/{r.get('name') or u}",
            }
        except Exception as exc:
            log(f"Reddit live user failed ({exc}), falling back to Arctic Shift")

    rows = _arctic_get("/users/search", {"author": u}, ttl=300) or []
    if not rows:
        raise RedditError(f"User u/{u} not found in Arctic Shift archive.")
    r = rows[0]
    meta = r.get("_meta") or {}
    return {
        "source": "arctic_shift",
        "username": r.get("author") or u,
        "post_karma": meta.get("post_karma"),
        "comment_karma": meta.get("comment_karma"),
        "total_karma": meta.get("total_karma"),
        "earliest_post_at": meta.get("earliest_post_at"),
        "earliest_comment_at": meta.get("earliest_comment_at"),
        "url": f"https://www.reddit.com/user/{r.get('author') or u}",
    }


def get_user_posts(username: str, limit: int = 15, after: str = "") -> dict[str, Any]:
    u = _normalize_user(username)
    size = max(1, min(100, int(limit)))
    if has_live_cookie():
        try:
            params: dict[str, str] = {"limit": str(size), "raw_json": "1"}
            if after and after.startswith("t3_"):
                params["after"] = after
            data = _live_json(f"{OLD_BASE}/user/{u}/submitted.json?{urllib.parse.urlencode(params)}", ttl=90)
            children = (data.get("data") or {}).get("children") or []
            items = [_fmt_post(c["data"]) for c in children if isinstance(c, dict) and isinstance(c.get("data"), dict)]
            return {
                "source": "reddit_live",
                "username": u,
                "count": len(items[:size]),
                "items": items[:size],
                "after": (data.get("data") or {}).get("after"),
            }
        except Exception as exc:
            log(f"Reddit live user posts failed ({exc}), falling back to Arctic Shift")

    params_a: dict[str, Any] = {"author": u, "sort": "desc", "limit": size}
    if after and not after.startswith("t3_"):
        params_a["before"] = after
    rows = _arctic_get("/posts/search", params_a, ttl=120) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= size and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "username": u, "count": len(items), "items": items, "after": nxt}


def get_user_comments(username: str, limit: int = 15, after: str = "") -> dict[str, Any]:
    u = _normalize_user(username)
    size = max(1, min(100, int(limit)))
    if has_live_cookie():
        try:
            params: dict[str, str] = {"limit": str(size), "raw_json": "1"}
            if after and after.startswith("t1_"):
                params["after"] = after
            data = _live_json(f"{OLD_BASE}/user/{u}/comments.json?{urllib.parse.urlencode(params)}", ttl=90)
            children = (data.get("data") or {}).get("children") or []
            items = [
                {
                    "id": c["data"].get("id"),
                    "subreddit": c["data"].get("subreddit"),
                    "link_id": c["data"].get("link_id"),
                    "score": c["data"].get("score"),
                    "created_utc": c["data"].get("created_utc"),
                    "body": clean_text(c["data"].get("body"), 400),
                    "url": f"https://www.reddit.com{c['data'].get('permalink')}" if c["data"].get("permalink") else None,
                }
                for c in children
                if isinstance(c, dict) and isinstance(c.get("data"), dict)
            ]
            return {
                "source": "reddit_live",
                "username": u,
                "count": len(items[:size]),
                "items": items[:size],
                "after": (data.get("data") or {}).get("after"),
            }
        except Exception as exc:
            log(f"Reddit live user comments failed ({exc}), falling back to Arctic Shift")

    params_a: dict[str, Any] = {"author": u, "sort": "desc", "limit": size}
    if after and not after.startswith("t1_"):
        params_a["before"] = after
    rows = _arctic_get("/comments/search", params_a, ttl=120) or []
    items = [
        {
            "id": r.get("id"),
            "subreddit": r.get("subreddit"),
            "link_id": r.get("link_id"),
            "score": r.get("score"),
            "created_utc": r.get("created_utc"),
            "body": clean_text(r.get("body"), 400),
            "url": f"https://www.reddit.com{r.get('permalink')}" if r.get("permalink") else None,
        }
        for r in rows
    ]
    nxt = str(items[-1]["created_utc"]) if len(items) >= size and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "username": u, "count": len(items), "items": items, "after": nxt}


def format_comments_text(data: dict[str, Any]) -> str:
    p = data["post"]
    lines = [
        f"### r/{p.get('subreddit')} ({data.get('source')}) — {p.get('title')}",
        f"by u/{p.get('author')} | id={p.get('id')} | score={p.get('score')} | {p.get('url')}",
    ]
    if p.get("body"):
        lines.append(p["body"][:1500])
    lines.append(f"\n--- comments ({data['comment_count']} top-level) ---")

    def _walk(items: list[dict[str, Any]]) -> None:
        for c in items:
            indent = "  " * c.get("depth", 0)
            body = (c.get("body") or "").replace("\n", f"\n{indent}  ")
            lines.append(f"{indent}- u/{c.get('author')} ({c.get('id')}, score={c.get('score')}): {body}")
            if c.get("replies"):
                _walk(c["replies"])

    _walk(data["comments"])
    if data.get("more_ids"):
        lines.append(f"\n(more_ids available for post {p.get('id')}: {','.join(data['more_ids'][:20])})")
    return "\n".join(lines)


def format_posts_text(data: dict[str, Any]) -> str:
    header = f"### Reddit ({data.get('source')})"
    if data.get("subreddit"):
        header += f" r/{data['subreddit']}"
    if data.get("query"):
        header += f" query={data['query']!r}"
    if data.get("username"):
        header += f" u/{data['username']}"
    lines = [f"{header} — {data.get('count', 0)} items"]
    for it in data.get("items") or []:
        lines.append(
            f"- [{it.get('id')}] r/{it.get('subreddit')} | u/{it.get('author')} | "
            f"score={it.get('score')} | comments={it.get('num_comments')}\n  {it.get('title')}\n  {it.get('url')}"
        )
        if it.get("body"):
            lines.append(f"  {clean_text(it['body'], 200)}")
    if data.get("after"):
        lines.append(f"(next: --after {data['after']})")
    return "\n".join(lines)
