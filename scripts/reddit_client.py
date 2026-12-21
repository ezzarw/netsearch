"""Strictly read-only Reddit client via the keyless Arctic Shift archive (stdlib only).

Note: Arctic Shift is a third-party archive. Keyword search requires a subreddit and
may time out on huge subreddits; scores/counts lag on brand-new posts. Timeout != empty.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from config import cache_get, cache_set, clean_text

BASE_URL = "https://arctic-shift.photon-reddit.com/api"
UA = "netsearch-cli/1.0 (read-only research tool)"
TIMEOUT = 25


class RedditError(RuntimeError):
    pass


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


def _get(path: str, params: dict[str, Any], ttl: int = 120, retried: bool = False) -> Any:
    clean_params = {k: str(v) for k, v in params.items() if v is not None and v != ""}
    url = f"{BASE_URL}{path}?{urllib.parse.urlencode(clean_params)}"
    cached = cache_get("reddit:" + url, ttl)
    if cached is not None:
        return cached
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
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
            return _get(path, params, ttl=ttl, retried=True)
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
                wait = 3.0
                if reset and reset.strip().isdigit():
                    wait = min(max(int(reset), 1), 10)
                time.sleep(wait)
                return _get(path, params, ttl=ttl, retried=True)
            raise RedditError(
                f"Arctic Shift throttled/timed out ({detail}). Timeout != empty; retry or use websearch site:reddit.com."
            )
        raise RedditError(f"Arctic Shift error: {detail}")

    data = payload.get("data") if isinstance(payload, dict) else payload
    cache_set("reddit:" + url, data)
    return data


_TIME_OFFSETS = {
    "hour": "1hour",
    "day": "1d",
    "week": "7d",
    "month": "30d",
    "year": "365d",
}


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
            c_nodes = ((replies.get("data") or {}).get("children") or [])
            children, sub_more = _parse_comment_tree(c_nodes, depth + 1)
            more_ids.extend(m for m in sub_more if m not in more_ids)
        if children:
            item["replies"] = children
        comments.append(item)
    return comments, more_ids


def search_posts(
    query: str, subreddit: str, limit: int = 15, time_filter: str = "all", after: str = ""
) -> dict[str, Any]:
    sub = _normalize_sub(subreddit)
    params: dict[str, Any] = {
        "subreddit": sub,
        "query": query,
        "sort": "desc",
        "limit": max(1, min(100, int(limit))),
    }
    if time_filter in _TIME_OFFSETS:
        params["after"] = _TIME_OFFSETS[time_filter]
    if after:
        params["before"] = after
    rows = _get("/posts/search", params, ttl=180) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= params["limit"] and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "subreddit": sub, "query": query, "count": len(items), "items": items, "after": nxt}


def browse_subreddit(subreddit: str, limit: int = 15, after: str = "") -> dict[str, Any]:
    sub = _normalize_sub(subreddit)
    params: dict[str, Any] = {"subreddit": sub, "sort": "desc", "limit": max(1, min(100, int(limit)))}
    if after:
        params["before"] = after
    rows = _get("/posts/search", params, ttl=90) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= params["limit"] and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "subreddit": sub, "count": len(items), "items": items, "after": nxt}


def search_subreddits(prefix: str, limit: int = 15) -> dict[str, Any]:
    clean = re.sub(r"^/?r/", "", prefix.strip(), flags=re.I).strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_]+", clean):
        raise RedditError("Subreddit prefix search accepts letters, digits, underscores only.")
    rows = _get("/subreddits/search", {"subreddit_prefix": clean, "limit": max(1, min(100, int(limit)))}, ttl=300) or []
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
    rows = _get("/subreddits/search", {"subreddit": sub}, ttl=300) or []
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
    rows = _get("/subreddits/rules", {"subreddits": sub}, ttl=600) or []
    if not rows:
        raise RedditError(f"No rules for r/{sub} in Arctic Shift archive.")
    rules = [
        {"name": rl.get("short_name"), "kind": rl.get("kind"), "description": clean_text(rl.get("description"), 240)}
        for rl in (rows[0].get("rules") or [])
    ]
    return {"source": "arctic_shift", "subreddit": sub, "rules": rules}


def get_post(post_id: str) -> dict[str, Any]:
    pid = _normalize_id(post_id)
    rows = _get("/posts/ids", {"ids": pid}, ttl=120) or []
    if not rows:
        raise RedditError(f"Post {pid} not found in Arctic Shift archive (may be brand new).")
    out = _fmt_post(rows[0], include_body=True)
    out["source"] = "arctic_shift"
    return out


def get_comments(post_id: str, limit: int = 100) -> dict[str, Any]:
    pid = _normalize_id(post_id)
    post = get_post(pid)
    raw_tree = _get(
        "/comments/tree",
        {"link_id": f"t3_{pid}", "limit": max(1, min(500, int(limit)))},
        ttl=90,
    ) or []
    comments, more_ids = _parse_comment_tree(raw_tree)
    return {
        "source": "arctic_shift",
        "post": post,
        "comment_count": len(comments),
        "comments": comments,
        "more_ids": more_ids[:100],
    }


def get_more_comments(comment_ids: list[str]) -> dict[str, Any]:
    ids = [_normalize_id(i) for i in comment_ids if i.strip()][:100]
    if not ids:
        raise RedditError("No valid comment IDs provided.")
    rows = _get("/comments/ids", {"ids": ",".join(ids)}, ttl=120) or []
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
    rows = _get("/users/search", {"author": u}, ttl=300) or []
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
    params: dict[str, Any] = {"author": u, "sort": "desc", "limit": max(1, min(100, int(limit)))}
    if after:
        params["before"] = after
    rows = _get("/posts/search", params, ttl=120) or []
    items = [_fmt_post(r) for r in rows]
    nxt = str(items[-1]["created_utc"]) if len(items) >= params["limit"] and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "username": u, "count": len(items), "items": items, "after": nxt}


def get_user_comments(username: str, limit: int = 15, after: str = "") -> dict[str, Any]:
    u = _normalize_user(username)
    params: dict[str, Any] = {"author": u, "sort": "desc", "limit": max(1, min(100, int(limit)))}
    if after:
        params["before"] = after
    rows = _get("/comments/search", params, ttl=120) or []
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
    nxt = str(items[-1]["created_utc"]) if len(items) >= params["limit"] and items[-1].get("created_utc") else None
    return {"source": "arctic_shift", "username": u, "count": len(items), "items": items, "after": nxt}


def format_comments_text(data: dict[str, Any]) -> str:
    p = data["post"]
    lines = [
        f"### r/{p.get('subreddit')} — {p.get('title')}",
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
        lines.append(f"\n(more_ids available: {','.join(data['more_ids'][:20])})")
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
