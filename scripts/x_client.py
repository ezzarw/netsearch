"""Strictly read-only unified X (Twitter) client.

Combines:
- Authenticated GraphQL (cookies + x-client-transaction-id + self-healing queryId
  from https://x.com/i/embed) for search, user lookup, profiles, timelines, followers.
- Passwordless public fallback (FxTwitter v2 API -> X oEmbed) for single tweets,
  long-form X Articles, unrolled author threads, conversation replies, and timelines.

Public paths use only Python stdlib; authenticated GraphQL optionally uses
`beautifulsoup4` and `xclienttransaction`.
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

from config import cache_get, cache_set, clean_text, config_dir, log, read_env_value, write_secret_file

WEB_BEARER = (
    "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8"
    "LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
)
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)
FX_V2 = "https://api.fxtwitter.com/2"
EMBED_PAGE = "https://x.com/i/embed"
TIMEOUT = 20
_OPS_RE = re.compile(r'queryId:"([A-Za-z0-9_-]{10,})",operationName:"([A-Za-z0-9_]+)"')

_sign_cache: dict[str, Any] = {"tx": None, "at": 0.0}
_last_req = [0.0]


class XError(RuntimeError):
    pass


def env_path() -> Path:
    return config_dir() / "x.env"


def endpoints_path() -> Path:
    return config_dir() / "endpoints_cache.json"


def _throttle(min_gap: float = 1.0) -> None:
    gap = time.time() - _last_req[0]
    if gap < min_gap:
        time.sleep(min_gap - gap)
    _last_req[0] = time.time()


def parse_tweet_ref(ref: str) -> str:
    s = (ref or "").strip()
    m = re.search(r"/status(?:es)?/(\d{1,25})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{1,25}", s):
        return s
    raise XError(f"Could not parse tweet ID from: {ref!r}")


def load_cookies() -> dict[str, str]:
    raw = read_env_value(env_path(), ("X_COOKIES", "TWITTER_COOKIES"))
    if not raw:
        return {}
    jar: dict[str, str] = {}
    ignored = {"domain", "path", "expires", "max-age", "samesite", "secure", "httponly"}
    try:
        if raw.startswith("["):
            parsed = json.loads(raw)
            for item in parsed:
                if isinstance(item, dict) and item.get("name") and item.get("value"):
                    jar[str(item["name"]).strip()] = str(item["value"]).strip()
                elif isinstance(item, str):
                    part = item.split(";")[0].strip()
                    if "=" in part:
                        k, v = part.split("=", 1)
                        jar[k.strip()] = v.strip()
        else:
            for part in raw.split(";"):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    if k.strip().lower() not in ignored:
                        jar[k.strip()] = v.strip()
    except (ValueError, TypeError):
        return {}
    if "auth_token" not in jar or "ct0" not in jar:
        return {}
    return jar


def has_auth_deps() -> bool:
    try:
        import bs4  # noqa: F401
        import x_client_transaction  # noqa: F401
        return True
    except ImportError:
        return False


def _http_get(url: str, hdrs: dict[str, str] | None = None, timeout: int = TIMEOUT) -> str:
    req = urllib.request.Request(url, headers=hdrs or {"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def _get_json(url: str, hdrs: dict[str, str] | None = None, tries: int = 2) -> Any:
    last: Exception | None = None
    for _ in range(tries):
        try:
            return json.loads(_http_get(url, hdrs))
        except Exception as exc:
            last = exc
            time.sleep(0.5)
    raise last if last is not None else XError(f"GET failed: {url}")


def _auth_headers(jar: dict[str, str], extra: dict[str, str] | None = None) -> dict[str, str]:
    h = {
        "authorization": f"Bearer {WEB_BEARER}",
        "x-csrf-token": jar.get("ct0", ""),
        "cookie": "; ".join(f"{k}={v}" for k, v in jar.items()),
        "x-twitter-auth-type": "OAuth2Session",
        "x-twitter-active-user": "yes",
        "x-twitter-client-language": "en",
        "user-agent": UA,
        "accept": "*/*",
        "referer": "https://x.com/",
    }
    if extra:
        h.update(extra)
    return h


def _page_headers(jar: dict[str, str]) -> dict[str, str]:
    return {
        "cookie": "; ".join(f"{k}={v}" for k, v in jar.items()),
        "user-agent": UA,
        "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "accept-language": "en-US,en;q=0.9",
    }


def _signer(jar: dict[str, str], force: bool = False):
    if not force and _sign_cache["tx"] is not None and time.time() - _sign_cache["at"] < 1800:
        return _sign_cache["tx"]
    import bs4
    from x_client_transaction import ClientTransaction
    from x_client_transaction.utils import get_ondemand_file_url

    html = _http_get(EMBED_PAGE, {"User-Agent": UA})
    soup = bs4.BeautifulSoup(html, "html.parser")
    try:
        ondemand_url = get_ondemand_file_url(response=soup)
    except AttributeError as exc:
        raise XError("X embed page missing signing script; check network.") from exc
    ondemand = _http_get(ondemand_url, {"User-Agent": UA})
    _sign_cache["tx"] = ClientTransaction(home_page_response=soup, ondemand_file_response=ondemand)
    _sign_cache["at"] = time.time()
    return _sign_cache["tx"]


def refresh_endpoints(jar: dict[str, str]) -> dict[str, dict[str, Any]]:
    html = _http_get(EMBED_PAGE, {"User-Agent": UA})
    main_js = sorted(
        set(re.findall(r'https://abs\.twimg\.com/responsive-web/client-web/main\.[^"\']+\.js', html))
    )
    if not main_js:
        raise XError("Could not locate X main bundle on /i/embed.")
    js = _http_get(main_js[0], {"User-Agent": UA})
    ops: dict[str, dict[str, Any]] = {}
    for m in _OPS_RE.finditer(js):
        qid, op = m.group(1), m.group(2)
        if op in ops:
            continue
        win = js[m.start() : m.start() + 4000]
        fs = re.search(r"featureSwitches:\[(.*?)\]", win, re.S)
        ft = re.search(r"fieldToggles:\[(.*?)\]", win, re.S)
        ops[op] = {
            "query_id": qid,
            "feature_switches": re.findall(r'"([^"]+)"', fs.group(1)) if fs else [],
            "field_toggles": re.findall(r'"([^"]+)"', ft.group(1)) if ft else [],
        }
    if not ops:
        raise XError("No GraphQL operations extracted from X bundle.")
    write_secret_file(endpoints_path(), json.dumps(ops, ensure_ascii=False, indent=1))
    log(f"Refreshed {len(ops)} X GraphQL operations.")
    return ops


def _load_endpoints(jar: dict[str, str]) -> dict[str, dict[str, Any]]:
    p = endpoints_path()
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
        except ValueError:
            pass
    return refresh_endpoints(jar)


def _gql(op: str, variables: dict[str, Any], retry: bool = True) -> Any:
    jar = load_cookies()
    if not jar:
        raise XError("No X cookies configured. Run: netsearch.py auth x")
    if not has_auth_deps():
        raise XError("Missing X auth dependencies. Run: netsearch.py setup --x")

    eps = _load_endpoints(jar)
    if op not in eps:
        eps = refresh_endpoints(jar)
    meta = eps.get(op)
    if not meta or not meta.get("query_id"):
        raise XError(f"Operation {op} missing from X endpoint table.")

    path = f"/graphql/{meta['query_id']}/{op}"
    ckey = "xgql:" + path + ":" + json.dumps(variables, sort_keys=True)
    cached = cache_get(ckey, ttl_seconds=60)
    if cached is not None:
        return cached

    tid = _signer(jar).generate_transaction_id(method="GET", path=path)
    feats = {k: True for k in (meta.get("feature_switches") or [])}
    togs = {k: True for k in (meta.get("field_toggles") or [])}
    url = (
        f"https://api.x.com{path}"
        f"?variables={urllib.parse.quote(json.dumps(variables, separators=(',', ':')))}"
    )
    if feats:
        url += f"&features={urllib.parse.quote(json.dumps(feats, separators=(',', ':')))}"
    if togs:
        url += f"&fieldToggles={urllib.parse.quote(json.dumps(togs, separators=(',', ':')))}"

    _throttle()
    req = urllib.request.Request(url, headers=_auth_headers(jar, {"x-client-transaction-id": tid}))
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read(300).decode("utf-8", "replace")
        if retry and exc.code in (404, 400):
            refresh_endpoints(jar)
            _sign_cache["tx"] = None
            return _gql(op, variables, retry=False)
        if retry and exc.code in (401, 403):
            _sign_cache["tx"] = None
            _signer(jar, force=True)
            return _gql(op, variables, retry=False)
        raise XError(f"X HTTP {exc.code}: {body[:200]}") from exc
    except Exception as exc:
        raise XError(f"X request error ({type(exc).__name__}): {exc}") from exc

    if isinstance(data, dict) and data.get("errors"):
        errs = data["errors"]
        if any(isinstance(e, dict) and e.get("code") == 326 for e in errs):
            raise XError(
                "X account challenge required (code 326): open https://x.com/account/access in your browser to unlock, then retry."
            )
        if not data.get("data"):
            raise XError(f"X API error: {json.dumps(errs, ensure_ascii=False)[:240]}")
    cache_set(ckey, data)
    return data


def _dig(node: Any, kind: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []

    def rec(o: Any) -> None:
        if isinstance(o, dict):
            ic = o.get("itemContent")
            if isinstance(ic, dict):
                key = "tweet_results" if kind == "tweet" else "user_results"
                holder = ic.get(key)
                if isinstance(holder, dict) and isinstance(holder.get("result"), dict):
                    out.append(holder["result"])
            for v in o.values():
                rec(v)
        elif isinstance(o, list):
            for v in o:
                rec(v)

    rec(node)
    return out


def _bottom_cursor(node: Any) -> str | None:
    found: list[str] = []

    def rec(o: Any) -> None:
        if isinstance(o, dict):
            if o.get("cursorType") == "Bottom" and o.get("value"):
                found.append(str(o["value"]))
            eid = str(o.get("entryId", ""))
            if eid.startswith("cursor-bottom-"):
                found.append(eid.partition("cursor-bottom-")[2])
            for v in o.values():
                rec(v)
        elif isinstance(o, list):
            for v in o:
                rec(v)

    rec(node)
    return found[-1] if found else None


def _fmt_gql_tweet(res: dict[str, Any], include_media: bool = False) -> dict[str, Any]:
    if res.get("__typename") == "TweetWithVisibilityResults":
        res = res.get("tweet") or {}
    legacy = res.get("legacy") or {}
    ure = (((res.get("core") or {}).get("user_results") or {}).get("result") or {})
    ucore = ure.get("core") or {}
    uleg = ure.get("legacy") or {}
    sn = ucore.get("screen_name") or uleg.get("screen_name")
    rid = res.get("rest_id") or legacy.get("id_str")
    note = (((res.get("note_tweet") or {}).get("note_tweet_results") or {}).get("result") or {})
    text = (note.get("text") or legacy.get("full_text") or legacy.get("text") or "").strip()
    out: dict[str, Any] = {
        "id": rid,
        "author": sn,
        "name": ucore.get("name") or uleg.get("name"),
        "created_at": legacy.get("created_at"),
        "text": text,
        "likes": legacy.get("favorite_count"),
        "reposts": legacy.get("retweet_count"),
        "replies": legacy.get("reply_count"),
        "views": (res.get("views") or {}).get("count"),
        "url": f"https://x.com/{sn}/status/{rid}" if sn and rid else None,
    }
    if include_media:
        media = (legacy.get("extended_entities") or {}).get("media") or []
        urls = [m.get("media_url_https") for m in media if m.get("media_url_https")]
        if urls:
            out["media"] = urls
    return out


def _fmt_fx_status(st: dict[str, Any], include_media: bool = False) -> dict[str, Any]:
    a = st.get("author") or {}
    sn = a.get("screen_name")
    tid = st.get("id")
    out: dict[str, Any] = {
        "id": tid,
        "author": sn,
        "name": a.get("name"),
        "created_at": st.get("created_at"),
        "text": (st.get("text") or ((st.get("raw_text") or {}).get("text") or "")).strip(),
        "likes": st.get("likes"),
        "reposts": st.get("reposts", st.get("retweets")),
        "replies": st.get("replies"),
        "views": st.get("views"),
        "url": st.get("url") or (f"https://x.com/{sn}/status/{tid}" if sn and tid else None),
    }
    art = st.get("article")
    if isinstance(art, dict):
        blocks = (art.get("content") or {}).get("blocks") or []
        out["article"] = {
            "title": art.get("title"),
            "text": "\n".join(b.get("text") or "" for b in blocks),
        }
    if include_media:
        media = st.get("media") or {}
        urls = [it["url"] for k in ("videos", "photos") for it in (media.get(k) or []) if it.get("url")]
        if urls:
            out["media"] = urls
    return out


def _fmt_gql_user(res: dict[str, Any]) -> dict[str, Any]:
    if res.get("__typename") == "UserWithVisibilityResults":
        res = res.get("user") or {}
    legacy = res.get("legacy") or {}
    core = res.get("core") or {}
    rel = res.get("relationship_counts") or {}
    twc = res.get("tweet_counts") or {}
    bio = res.get("profile_bio") or {}
    sn = core.get("screen_name") or legacy.get("screen_name")
    return {
        "id": res.get("rest_id") or legacy.get("id_str"),
        "screen_name": sn,
        "name": core.get("name") or legacy.get("name"),
        "bio": clean_text(bio.get("description") or legacy.get("description") or "", 300),
        "followers": rel.get("followers", legacy.get("followers_count")),
        "following": rel.get("following", legacy.get("friends_count")),
        "tweets": twc.get("tweets", legacy.get("statuses_count")),
        "location": (res.get("location") or {}).get("location"),
        "verified": bool((res.get("verification") or {}).get("verified") or res.get("is_blue_verified")),
        "created_at": core.get("created_at") or legacy.get("created_at"),
        "url": f"https://x.com/{sn}" if sn else None,
    }


def _oembed_tweet(tid: str) -> dict[str, Any]:
    url = f"https://publish.twitter.com/oembed?url=https://x.com/i/status/{tid}&omit_script=true"
    data = _get_json(url, tries=1)
    frag = data.get("html") or ""
    p_m = re.search(r"<p[^>]*>(.*?)</p>", frag, re.S)
    txt = p_m.group(1) if p_m else frag
    txt = re.sub(r"<br\s*/?>", "\n", txt, flags=re.I)
    txt = re.sub(r"<[^>]+>", "", txt)
    txt = _html.unescape(txt).strip()
    author_url = data.get("author_url") or ""
    sn = author_url.rstrip("/").rsplit("/", 1)[-1] if author_url else None
    return {
        "id": tid,
        "author": sn,
        "name": data.get("author_name"),
        "text": txt,
        "url": f"https://x.com/{sn}/status/{tid}" if sn else f"https://x.com/i/status/{tid}",
        "served_via": "oembed",
    }


def _get_user_id(handle: str) -> str:
    name = handle.lstrip("@").strip()
    if name.isdigit():
        return name
    data = _gql("UserByScreenName", {"screen_name": name, "withGrokTranslatedBio": True})
    uid = (((data.get("data") or {}).get("user") or {}).get("result") or {}).get("rest_id")
    if not uid:
        raise XError(f"User @{name} not found.")
    return str(uid)


def search_tweets(query: str, count: int = 15, product: str = "Latest", cursor: str = "", include_media: bool = False) -> dict[str, Any]:
    limit = max(1, min(100, int(count)))
    variables: dict[str, Any] = {
        "rawQuery": query,
        "count": limit,
        "querySource": "typed_query",
        "product": product if product in ("Latest", "Top") else "Latest",
    }
    if cursor:
        variables["cursor"] = cursor
    data = _gql("SearchTimeline", variables)
    raw = _dig(data, "tweet")
    seen, items = set(), []
    for r in raw:
        it = _fmt_gql_tweet(r, include_media=include_media)
        if it.get("id") and it["id"] not in seen:
            seen.add(it["id"])
            items.append(it)
            if len(items) >= limit:
                break
    return {"source": "x_graphql", "query": query, "count": len(items), "items": items, "cursor": _bottom_cursor(data)}


def search_users(query: str, count: int = 10, cursor: str = "") -> dict[str, Any]:
    limit = max(1, min(50, int(count)))
    variables: dict[str, Any] = {"rawQuery": query, "count": limit, "querySource": "typed_query", "product": "People"}
    if cursor:
        variables["cursor"] = cursor
    data = _gql("SearchTimeline", variables)
    raw = _dig(data, "user")
    seen, items = set(), []
    for r in raw:
        it = _fmt_gql_user(r)
        if it.get("id") and it["id"] not in seen:
            seen.add(it["id"])
            items.append(it)
            if len(items) >= limit:
                break
    return {"source": "x_graphql", "query": query, "count": len(items), "items": items, "cursor": _bottom_cursor(data)}


def get_profile(handle: str) -> dict[str, Any]:
    name = handle.lstrip("@").strip()
    if load_cookies() and has_auth_deps():
        try:
            data = _gql("UserByScreenName", {"screen_name": name, "withGrokTranslatedBio": True})
            res = (((data.get("data") or {}).get("user") or {}).get("result") or {})
            if res:
                out = _fmt_gql_user(res)
                out["source"] = "x_graphql"
                return out
        except Exception as exc:
            log(f"GraphQL profile failed ({exc}), falling back to fxtwitter")
    data = _get_json(f"{FX_V2}/profile/{urllib.parse.quote(name, safe='')}")
    u = data.get("user") or {}
    if not u:
        raise XError(f"Profile @{name} not found.")
    return {
        "source": "fxtwitter",
        "screen_name": u.get("screen_name"),
        "name": u.get("name"),
        "bio": clean_text(u.get("description") or "", 300),
        "followers": u.get("followers"),
        "following": u.get("following"),
        "tweets": u.get("tweets"),
        "location": u.get("location"),
        "joined": u.get("joined"),
        "url": u.get("url") or f"https://x.com/{name}",
    }


def get_timeline(handle: str, count: int = 15, cursor: str = "", include_media: bool = False) -> dict[str, Any]:
    name = handle.lstrip("@").strip()
    limit = max(1, min(100, int(count)))
    if load_cookies() and has_auth_deps() and not cursor.startswith("fxtwitter:"):
        try:
            uid = _get_user_id(name)
            variables: dict[str, Any] = {"userId": uid, "count": limit, "includePromotedContent": False, "withVoice": True}
            if cursor:
                variables["cursor"] = cursor
            data = _gql("UserTweets", variables)
            seen, items = set(), []
            for r in _dig(data, "tweet"):
                it = _fmt_gql_tweet(r, include_media=include_media)
                if it.get("id") and it["id"] not in seen:
                    seen.add(it["id"])
                    items.append(it)
                    if len(items) >= limit:
                        break
            return {"source": "x_graphql", "handle": name, "count": len(items), "items": items, "cursor": _bottom_cursor(data)}
        except Exception as exc:
            if cursor:
                raise
            log(f"GraphQL timeline failed ({exc}), falling back to fxtwitter")
    fx_cur = cursor.removeprefix("fxtwitter:")
    params = {"count": limit}
    if fx_cur:
        params["cursor"] = fx_cur
    data = _get_json(f"{FX_V2}/profile/{urllib.parse.quote(name, safe='')}/statuses?{urllib.parse.urlencode(params)}")
    items = [_fmt_fx_status(r, include_media=include_media) for r in (data.get("results") or []) if r.get("type") == "status"]
    bot = (data.get("cursor") or {}).get("bottom")
    return {
        "source": "fxtwitter",
        "handle": name,
        "count": len(items[:limit]),
        "items": items[:limit],
        "cursor": f"fxtwitter:{bot}" if bot else None,
    }


def get_tweet(ref: str, include_media: bool = False) -> dict[str, Any]:
    tid = parse_tweet_ref(ref)
    if load_cookies() and has_auth_deps():
        try:
            data = _gql(
                "TweetResultByRestId",
                {"tweetId": tid, "withCommunity": False, "includePromotedContent": False, "withVoice": False},
            )
            res = (((data.get("data") or {}).get("tweetResult") or {}).get("result") or {})
            if res:
                out = _fmt_gql_tweet(res, include_media=include_media)
                if str(out.get("id")) == tid:
                    out["source"] = "x_graphql"
                    return out
        except Exception as exc:
            log(f"GraphQL tweet failed ({exc}), falling back to fxtwitter/oEmbed")
    try:
        data = _get_json(f"{FX_V2}/status/{tid}")
        st = (data or {}).get("status") or (data or {}).get("tweet")
        if isinstance(st, dict) and str(st.get("id")) == tid:
            out = _fmt_fx_status(st, include_media=include_media)
            out["source"] = "fxtwitter"
            return out
    except Exception:
        pass
    return _oembed_tweet(tid)


def get_thread(ref: str, include_media: bool = False) -> dict[str, Any]:
    tid = parse_tweet_ref(ref)
    data = _get_json(f"{FX_V2}/thread/{tid}")
    thread = [_fmt_fx_status(s, include_media=include_media) for s in (data.get("thread") or [])]
    return {"source": "fxtwitter", "tweet_id": tid, "count": len(thread), "thread": thread}


def get_replies(ref: str, count: int = 30, include_media: bool = False) -> dict[str, Any]:
    tid = parse_tweet_ref(ref)
    limit = max(1, min(100, int(count)))
    try:
        data = _get_json(f"{FX_V2}/conversation/{tid}")
        root = _fmt_fx_status(data["status"], include_media=include_media) if data.get("status") else None
        thread = [_fmt_fx_status(s, include_media=include_media) for s in (data.get("thread") or [])]
        replies = [_fmt_fx_status(s, include_media=include_media) for s in (data.get("replies") or [])[:limit]]
        return {
            "source": "fxtwitter",
            "tweet_id": tid,
            "root": root,
            "thread": thread,
            "reply_count": len(replies),
            "replies": replies,
            "cursor": (data.get("cursor") or {}).get("bottom"),
        }
    except Exception as exc:
        if not (load_cookies() and has_auth_deps()):
            raise XError(f"Failed to fetch replies for {tid}: {exc}") from exc
        # Fallback to authenticated TweetDetail GraphQL
        gdata = _gql(
            "TweetDetail",
            {
                "focalTweetId": tid,
                "with_rux_injections": False,
                "includePromotedContent": False,
                "withCommunity": True,
                "withQuickPromoteEligibilityTweetFields": False,
                "withBirdwatchNotes": True,
                "withVoice": True,
            },
        )
        tweets = [_fmt_gql_tweet(r, include_media=include_media) for r in _dig(gdata, "tweet")]
        root = next((t for t in tweets if str(t.get("id")) == tid), None)
        replies = [t for t in tweets if str(t.get("id")) != tid][:limit]
        return {
            "source": "x_graphql",
            "tweet_id": tid,
            "root": root,
            "thread": [],
            "reply_count": len(replies),
            "replies": replies,
            "cursor": _bottom_cursor(gdata),
        }


def get_followers(handle: str, count: int = 20, cursor: str = "") -> dict[str, Any]:
    uid = _get_user_id(handle)
    limit = max(1, min(100, int(count)))
    variables: dict[str, Any] = {"userId": uid, "count": limit, "includePromotedContent": False}
    if cursor:
        variables["cursor"] = cursor
    data = _gql("Followers", variables)
    items = [_fmt_gql_user(r) for r in _dig(data, "user")][:limit]
    return {"source": "x_graphql", "handle": handle.lstrip("@"), "count": len(items), "items": items, "cursor": _bottom_cursor(data)}


def get_following(handle: str, count: int = 20, cursor: str = "") -> dict[str, Any]:
    uid = _get_user_id(handle)
    limit = max(1, min(100, int(count)))
    variables: dict[str, Any] = {"userId": uid, "count": limit, "includePromotedContent": False}
    if cursor:
        variables["cursor"] = cursor
    data = _gql("Following", variables)
    items = [_fmt_gql_user(r) for r in _dig(data, "user")][:limit]
    return {"source": "x_graphql", "handle": handle.lstrip("@"), "count": len(items), "items": items, "cursor": _bottom_cursor(data)}


def get_trends(woeid: int = 1) -> dict[str, Any]:
    jar = load_cookies()
    if not jar:
        raise XError("Trends require X cookies. Run: netsearch.py auth x")
    url = f"https://api.x.com/1.1/trends/place.json?id={int(woeid)}"
    _throttle()
    try:
        data = json.loads(_http_get(url, _auth_headers(jar)))
    except urllib.error.HTTPError as exc:
        body = exc.read(200).decode("utf-8", "replace")
        raise XError(f"X trends HTTP {exc.code}: {body[:160]}") from exc
    except Exception as exc:
        raise XError(f"X trends failed ({type(exc).__name__}): {exc}") from exc
    trends = (data[0].get("trends") or []) if isinstance(data, list) and data else []
    items = [{"name": t.get("name"), "volume": t.get("tweet_volume")} for t in trends]
    return {"source": "x_v11", "woeid": int(woeid), "count": len(items), "trends": items}


def format_tweets_text(data: dict[str, Any]) -> str:
    header = f"### X ({data.get('source')})"
    if data.get("query"):
        header += f" query={data['query']!r}"
    if data.get("handle"):
        header += f" @{data['handle']}"
    items = data.get("items") or data.get("thread") or []
    lines = [f"{header} — {len(items)} items"]
    for t in items:
        lines.append(
            f"- @{t.get('author')} ({t.get('id')}) [{t.get('created_at', '')[:16]} | "
            f"♥{t.get('likes')} ↻{t.get('reposts')} 💬{t.get('replies')} 👁{t.get('views')}]\n"
            f"  {clean_text(t.get('text'), 500)}\n  {t.get('url')}"
        )
        if t.get("article"):
            lines.append(f"  [Article] {t['article'].get('title')}: {clean_text(t['article'].get('text'), 600)}")
        if t.get("media"):
            lines.append(f"  media: {', '.join(t['media'][:4])}")
    if data.get("cursor"):
        lines.append(f"(next: --cursor {data['cursor']})")
    return "\n".join(lines)


def format_replies_text(data: dict[str, Any]) -> str:
    lines = [f"### X Conversation ({data.get('source')}) {data.get('tweet_id')}"]
    root = data.get("root")
    if root:
        lines.append(
            f"ROOT @{root.get('author')} ({root.get('id')}): {clean_text(root.get('text'), 800)}\n"
            f"  {root.get('url')}"
        )
    if data.get("thread"):
        lines.append(f"\n--- thread ({len(data['thread'])}) ---")
        for t in data["thread"]:
            lines.append(f"- @{t.get('author')} ({t.get('id')}): {clean_text(t.get('text'), 500)}")
    lines.append(f"\n--- replies ({data.get('reply_count', 0)}) ---")
    for r in data.get("replies") or []:
        lines.append(
            f"- @{r.get('author')} ({r.get('id')}) [♥{r.get('likes')} 💬{r.get('replies')}]: "
            f"{clean_text(r.get('text'), 400)}"
        )
    if data.get("cursor"):
        lines.append(f"(next: --cursor {data['cursor']})")
    return "\n".join(lines)
