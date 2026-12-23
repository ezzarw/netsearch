#!/usr/bin/env python3
"""NetSearch — portable, strictly read-only CLI for X, Threads, and Reddit.

Works from any directory, OS, or AI agent (OpenCode, Claude Code, Codex, Antigravity).
No MCP servers required. Run `doctor` to inspect capabilities and `setup` to install
optional dependencies (authenticated X GraphQL + Threads Playwright Chromium).
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import config  # noqa: E402
import reddit_client  # noqa: E402
import threads_client  # noqa: E402
import x_client  # noqa: E402


def _cmd_doctor(args: argparse.Namespace) -> int:
    x_jar = x_client.load_cookies()
    x_deps = x_client.has_auth_deps()
    t_cookie = bool(threads_client.load_cookie_string())
    t_deps = threads_client.has_deps()
    info = {
        "skill_dir": str(config.skill_dir()),
        "config_dir": str(config.config_dir()),
        "cache_dir": str(config.cache_dir()),
        "python": sys.executable,
        "platform": sys.platform,
        "capabilities": {
            "reddit_keyless": True,
            "reddit_live_cookie": reddit_client.has_live_cookie(),
            "x_public_read": True,
            "x_graphql_search": bool(x_jar) and x_deps,
            "x_cookies_present": bool(x_jar),
            "x_deps_installed": x_deps,
            "threads_crawler": t_deps,
            "threads_cookie_present": t_cookie,
        },
        "env_files": {
            "x": {"path": str(x_client.env_path()), "exists": x_client.env_path().exists()},
            "threads": {"path": str(threads_client.env_path()), "exists": threads_client.env_path().exists()},
            "reddit": {"path": str(reddit_client.env_path()), "exists": reddit_client.env_path().exists()},
        },
    }
    if args.json:
        config.emit(info, as_json=True)
    else:
        c = info["capabilities"]
        print("### NetSearch Doctor")
        print(f"skill_dir  : {info['skill_dir']}")
        print(f"config_dir : {info['config_dir']}")
        print(f"python     : {info['python']} ({info['platform']})")
        r_mode = "live cookie + Arctic Shift fallback" if c["reddit_live_cookie"] else "keyless Arctic Shift (stdlib only)"
        print(f"reddit     : OK ({r_mode})")
        print(f"x public   : OK (tweet/thread/replies/timeline, stdlib only)")
        print(f"x search   : {'OK' if c['x_graphql_search'] else 'MISSING'} (deps={c['x_deps_installed']}, cookies={c['x_cookies_present']})")
        print(f"threads    : {'OK' if c['threads_crawler'] else 'MISSING'} (deps={c['threads_crawler']}, cookies={c['threads_cookie_present']})")
    return 0


def _cmd_setup(args: argparse.Namespace) -> int:
    sdir = config.skill_dir()
    venv_dir = sdir / ".venv"
    venv_py = venv_dir / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
    extra = "all" if (args.all or (not args.x and not args.threads)) else ("x" if args.x else "threads")

    uv = shutil.which("uv")
    if uv:
        if not venv_py.exists():
            subprocess.check_call([uv, "venv", str(venv_dir)])
        pkgs = []
        if extra in ("x", "all"):
            pkgs += ["beautifulsoup4>=4.12", "xclienttransaction>=1.0.0"]
        if extra in ("threads", "all"):
            pkgs += ["beautifulsoup4>=4.12", "playwright>=1.40"]
        subprocess.check_call([uv, "pip", "install", "--python", str(venv_py), *sorted(set(pkgs))])
    else:
        if not venv_py.exists():
            subprocess.check_call([sys.executable, "-m", "venv", str(venv_dir)])
        pkgs = []
        if extra in ("x", "all"):
            pkgs += ["beautifulsoup4>=4.12", "xclienttransaction>=1.0.0"]
        if extra in ("threads", "all"):
            pkgs += ["beautifulsoup4>=4.12", "playwright>=1.40"]
        subprocess.check_call([str(venv_py), "-m", "pip", "install", *sorted(set(pkgs))])

    if extra in ("threads", "all"):
        subprocess.check_call([str(venv_py), "-m", "playwright", "install", "chromium"])

    print(f"Setup complete ({extra}). Python: {venv_py}")
    return 0


def _cmd_auth(args: argparse.Namespace) -> int:
    if args.platform == "x":
        if args.from_json:
            raw = Path(args.from_json).expanduser().read_text(encoding="utf-8")
            items = json.loads(raw)
            jar = {str(i["name"]): str(i["value"]) for i in items if isinstance(i, dict) and i.get("name")}
            auth_token = jar.get("auth_token", "")
            ct0 = jar.get("ct0", "")
            twid = jar.get("twid", "")
        else:
            auth_token = getpass.getpass("X auth_token: ").strip()
            ct0 = getpass.getpass("X ct0: ").strip()
            twid = getpass.getpass("X twid (optional): ").strip()
        if not auth_token or not ct0:
            print("Error: auth_token and ct0 are required.", file=sys.stderr)
            return 2
        cookies = [f"auth_token={auth_token}; Domain=.x.com", f"ct0={ct0}; Domain=.x.com"]
        if twid:
            cookies.append(f"twid={twid}; Domain=.x.com")
        out = config.write_secret_file(x_client.env_path(), f"TWITTER_COOKIES='{json.dumps(cookies)}'\n")
        print(f"Saved X cookies to {out} (mode 600).")
        return 0

    if args.platform == "threads":
        if args.from_json:
            raw = Path(args.from_json).expanduser().read_text(encoding="utf-8")
            items = json.loads(raw)
            wanted = {"ig_did", "mid", "csrftoken", "ds_user_id", "ps_l", "ps_n", "sessionid"}
            parts = [
                f"{i['name']}={i['value']}"
                for i in items
                if isinstance(i, dict) and i.get("name") in wanted and i.get("value") is not None
            ]
            cookie_str = "; ".join(parts)
        else:
            cookie_str = getpass.getpass("THREADS_SESSION_COOKIE header string: ").strip()
        if "sessionid=" not in cookie_str:
            print("Error: cookie string must include sessionid=...", file=sys.stderr)
            return 2
        out = config.write_secret_file(threads_client.env_path(), f'THREADS_SESSION_COOKIE="{cookie_str}"\n')
        print(f"Saved Threads cookies to {out} (mode 600).")
        return 0

    if args.platform == "reddit":
        if args.from_json:
            raw = Path(args.from_json).expanduser().read_text(encoding="utf-8")
            items = json.loads(raw)
            wanted = {"reddit_session", "token_v2", "csrf_token", "loid", "edgebucket", "csv", "pc", "session_tracker"}
            parts = [
                f"{i['name']}={i['value']}"
                for i in items
                if isinstance(i, dict) and i.get("name") in wanted and i.get("value") is not None
            ]
            cookie_str = "; ".join(parts)
        else:
            cookie_str = getpass.getpass("REDDIT_SESSION_COOKIE header string: ").strip()
        if "reddit_session=" not in cookie_str and "token_v2=" not in cookie_str:
            print("Error: cookie string must include reddit_session=... or token_v2=...", file=sys.stderr)
            return 2
        out = config.write_secret_file(reddit_client.env_path(), f'REDDIT_SESSION_COOKIE="{cookie_str}"\n')
        print(f"Saved Reddit cookies to {out} (mode 600).")
        return 0
    return 2


def _cmd_x(args: argparse.Namespace) -> int:
    sub = args.action
    if sub == "search":
        data = x_client.search_tweets(args.query, args.limit, args.product, args.cursor, args.media)
        config.emit(data, args.json, x_client.format_tweets_text(data))
    elif sub == "users":
        data = x_client.search_users(args.query, args.limit, args.cursor)
        lines = [f"### X Users ({data['count']}) query={data['query']!r}"]
        for u in data["items"]:
            lines.append(
                f"- @{u.get('screen_name')} ({u.get('name')}) | followers={u.get('followers')} | "
                f"tweets={u.get('tweets')}\n  {u.get('bio')}\n  {u.get('url')}"
            )
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "profile":
        data = x_client.get_profile(args.handle)
        txt = (
            f"### @{data.get('screen_name')} ({data.get('name')}) [{data.get('source')}]\n"
            f"followers={data.get('followers')} following={data.get('following')} tweets={data.get('tweets')}\n"
            f"{data.get('bio')}\n{data.get('url')}"
        )
        config.emit(data, args.json, txt)
    elif sub == "timeline":
        data = x_client.get_timeline(args.handle, args.limit, args.cursor, args.media)
        config.emit(data, args.json, x_client.format_tweets_text(data))
    elif sub == "tweet":
        data = x_client.get_tweet(args.ref, args.media)
        config.emit(data, args.json, x_client.format_tweets_text({"source": data.get("source"), "items": [data]}))
    elif sub == "thread":
        data = x_client.get_thread(args.ref, args.media)
        config.emit(data, args.json, x_client.format_tweets_text(data))
    elif sub == "replies":
        data = x_client.get_replies(args.ref, args.limit, args.media)
        config.emit(data, args.json, x_client.format_replies_text(data))
    elif sub == "followers":
        data = x_client.get_followers(args.handle, args.limit, args.cursor)
        lines = [f"### Followers of @{data['handle']} ({data['count']})"]
        for u in data["items"]:
            lines.append(f"- @{u.get('screen_name')} ({u.get('followers')}): {config.clean_text(u.get('bio'), 140)}")
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "following":
        data = x_client.get_following(args.handle, args.limit, args.cursor)
        lines = [f"### Following by @{data['handle']} ({data['count']})"]
        for u in data["items"]:
            lines.append(f"- @{u.get('screen_name')} ({u.get('followers')}): {config.clean_text(u.get('bio'), 140)}")
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "trends":
        data = x_client.get_trends(args.woeid)
        lines = [f"### X Trends (woeid={data['woeid']})"] + [
            f"- {t['name']}" + (f" ({t['volume']})" if t.get("volume") else "")
            for t in data["trends"][: args.limit]
        ]
        config.emit(data, args.json, "\n".join(lines))
    return 0


def _cmd_threads(args: argparse.Namespace) -> int:
    sub = args.action
    if sub == "search":
        data = threads_client.search_batch(args.queries, args.limit, args.media)
        config.emit(data, args.json, threads_client.format_search_text(data))
    elif sub == "profile":
        data = threads_client.get_profile(args.handle, include_posts=not args.no_posts, limit=args.limit, include_media=args.media)
        p = data.get("profile") or {}
        url_str = p.get("url") or f"https://www.threads.com/@{data['handle']}"
        lines = [
            f"### Threads @{data['handle']} ({p.get('name')})",
            f"followers={p.get('followers')} verified={p.get('verified')} | {url_str}",
        ]
        if p.get("bio"):
            lines.append(p["bio"])
        if data.get("posts"):
            lines.append(f"\n--- recent posts ({len(data['posts'])}) ---")
            for it in data["posts"]:
                lines.append(
                    f"- ({it.get('id')}) [{it.get('published_at') or ''} | ♥{it.get('likes')} 💬{it.get('replies')}]: "
                    f"{config.clean_text(it.get('text'), 400)}\n  {it.get('url')}"
                )
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "thread":
        data = threads_client.get_thread(args.ref, include_replies=True, limit=args.limit, include_media=args.media)
        config.emit(data, args.json, threads_client.format_thread_text(data))
    elif sub == "replies":
        data = threads_client.get_thread(args.ref, include_replies=True, limit=args.limit, include_media=args.media)
        config.emit(data, args.json, threads_client.format_thread_text(data))
    return 0


def _cmd_reddit(args: argparse.Namespace) -> int:
    sub = args.action
    if sub == "search":
        data = reddit_client.search_posts(args.query, args.subreddit, args.limit, args.time, args.sort, args.after)
        config.emit(data, args.json, reddit_client.format_posts_text(data))
    elif sub == "browse":
        data = reddit_client.browse_subreddit(args.subreddit, args.limit, args.sort, args.time, args.after)
        config.emit(data, args.json, reddit_client.format_posts_text(data))
    elif sub == "subreddits":
        data = reddit_client.search_subreddits(args.prefix, args.limit)
        lines = [f"### Subreddits ({data['source']}) matching {data['prefix']!r} ({data['count']})"]
        for s in data["items"]:
            lines.append(f"- r/{s['name']} ({s.get('subscribers')} subs): {s.get('description')}")
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "subreddit":
        data = reddit_client.get_subreddit(args.subreddit)
        txt = f"### r/{data.get('name')} ({data.get('source')}) — {data.get('title')}\nsubscribers={data.get('subscribers')}\n{data.get('description')}"
        config.emit(data, args.json, txt)
    elif sub == "rules":
        data = reddit_client.get_rules(args.subreddit)
        lines = [f"### Rules r/{data['subreddit']} ({data.get('source')})"] + [f"- {r['name']}: {r['description']}" for r in data["rules"]]
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "post":
        data = reddit_client.get_post(args.ref)
        config.emit(data, args.json, reddit_client.format_posts_text({"source": data.get("source"), "count": 1, "items": [data]}))
    elif sub == "comments":
        data = reddit_client.get_comments(args.ref, args.limit, args.sort)
        config.emit(data, args.json, reddit_client.format_comments_text(data))
    elif sub == "more":
        ids = [i.strip() for i in args.ids.split(",") if i.strip()]
        data = reddit_client.get_more_comments(ids, args.post)
        lines = [f"### Expanded Reddit Comments ({data.get('source')}, {data['count']})"] + [
            f"- u/{c.get('author')} ({c.get('id')}, score={c.get('score')}): {config.clean_text(c.get('body'), 500)}"
            for c in data["items"]
        ]
        config.emit(data, args.json, "\n".join(lines))
    elif sub == "user":
        data = reddit_client.get_user(args.username)
        txt = (
            f"### u/{data.get('username')} ({data.get('source')})\n"
            f"karma={data.get('total_karma')} (post={data.get('post_karma')}, comment={data.get('comment_karma')})\n"
            f"{data.get('url')}"
        )
        config.emit(data, args.json, txt)
    elif sub == "user-posts":
        data = reddit_client.get_user_posts(args.username, args.limit, args.after)
        config.emit(data, args.json, reddit_client.format_posts_text(data))
    elif sub == "user-comments":
        data = reddit_client.get_user_comments(args.username, args.limit, args.after)
        lines = [f"### Comments by u/{data['username']} ({data['count']})"] + [
            f"- [{c.get('id')}] r/{c.get('subreddit')} (score={c.get('score')}): {c.get('body')}"
            for c in data["items"]
        ]
        if data.get("after"):
            lines.append(f"(next: --after {data['after']})")
        config.emit(data, args.json, "\n".join(lines))
    return 0


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", help="Emit clean JSON output")
    common.add_argument("--media", action="store_true", help="Include media CDN URLs")

    parser = argparse.ArgumentParser(prog="netsearch", description="Strictly read-only social deep-research CLI.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_doc = sub.add_parser("doctor", parents=[common], help="Check environment, deps, and cookie status")
    p_doc.set_defaults(func=_cmd_doctor)

    p_setup = sub.add_parser("setup", help="Create skill-local .venv and install optional deps")
    p_setup.add_argument("--x", action="store_true", help="Install X GraphQL deps")
    p_setup.add_argument("--threads", action="store_true", help="Install Threads Playwright + Chromium")
    p_setup.add_argument("--all", action="store_true", help="Install everything (default)")
    p_setup.set_defaults(func=_cmd_setup)

    p_auth = sub.add_parser("auth", help="Interactively save cookies to config dir (chmod 600)")
    p_auth.add_argument("platform", choices=["x", "threads", "reddit"])
    p_auth.add_argument("--from-json", help="Import cookies from browser Cookie-Editor JSON export")
    p_auth.set_defaults(func=_cmd_auth)

    # X
    p_x = sub.add_parser("x", help="Read-only X (Twitter) commands")
    xs = p_x.add_subparsers(dest="action", required=True)
    for name, fn_args in [
        ("search", lambda p: (p.add_argument("query"), p.add_argument("--limit", type=int, default=15), p.add_argument("--product", choices=["Latest", "Top"], default="Latest"), p.add_argument("--cursor", default=""))),
        ("users", lambda p: (p.add_argument("query"), p.add_argument("--limit", type=int, default=10), p.add_argument("--cursor", default=""))),
        ("profile", lambda p: p.add_argument("handle")),
        ("timeline", lambda p: (p.add_argument("handle"), p.add_argument("--limit", type=int, default=15), p.add_argument("--cursor", default=""))),
        ("tweet", lambda p: p.add_argument("ref")),
        ("thread", lambda p: p.add_argument("ref")),
        ("replies", lambda p: (p.add_argument("ref"), p.add_argument("--limit", type=int, default=30))),
        ("followers", lambda p: (p.add_argument("handle"), p.add_argument("--limit", type=int, default=20), p.add_argument("--cursor", default=""))),
        ("following", lambda p: (p.add_argument("handle"), p.add_argument("--limit", type=int, default=20), p.add_argument("--cursor", default=""))),
        ("trends", lambda p: (p.add_argument("--woeid", type=int, default=1), p.add_argument("--limit", type=int, default=20))),
    ]:
        sp = xs.add_parser(name, parents=[common])
        fn_args(sp)
        sp.set_defaults(func=_cmd_x)

    # Threads
    p_t = sub.add_parser("threads", help="Read-only Meta Threads commands")
    ts = p_t.add_subparsers(dest="action", required=True)
    sp = ts.add_parser("search", parents=[common], help="Search one or more queries in a single browser launch")
    sp.add_argument("queries", nargs="+")
    sp.add_argument("--limit", type=int, default=10)
    sp.set_defaults(func=_cmd_threads)
    sp = ts.add_parser("profile", parents=[common])
    sp.add_argument("handle")
    sp.add_argument("--limit", type=int, default=10)
    sp.add_argument("--no-posts", action="store_true")
    sp.set_defaults(func=_cmd_threads)
    for name in ("thread", "replies"):
        sp = ts.add_parser(name, parents=[common])
        sp.add_argument("ref")
        sp.add_argument("--limit", type=int, default=30)
        sp.set_defaults(func=_cmd_threads)

    # Reddit
    p_r = sub.add_parser("reddit", help="Read-only Reddit commands (live cookie + keyless Arctic Shift fallback)")
    rs = p_r.add_subparsers(dest="action", required=True)
    sp = rs.add_parser("search", parents=[common])
    sp.add_argument("query")
    sp.add_argument("-s", "--subreddit", default="", help="Optional with cookie; required in keyless Arctic Shift mode")
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--sort", choices=["relevance", "hot", "top", "new", "comments"], default="relevance")
    sp.add_argument("--time", choices=["hour", "day", "week", "month", "year", "all"], default="all")
    sp.add_argument("--after", default="")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("browse", parents=[common])
    sp.add_argument("subreddit")
    sp.add_argument("--limit", type=int, default=15)
    sp.add_argument("--sort", choices=["hot", "new", "top", "rising", "controversial"], default="hot")
    sp.add_argument("--time", choices=["hour", "day", "week", "month", "year", "all"], default="week")
    sp.add_argument("--after", default="")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("subreddits", parents=[common])
    sp.add_argument("prefix")
    sp.add_argument("--limit", type=int, default=15)
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("subreddit", parents=[common])
    sp.add_argument("subreddit")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("rules", parents=[common])
    sp.add_argument("subreddit")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("post", parents=[common])
    sp.add_argument("ref")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("comments", parents=[common])
    sp.add_argument("ref")
    sp.add_argument("--limit", type=int, default=100)
    sp.add_argument("--sort", choices=["best", "top", "new", "controversial", "old", "qa"], default="best")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("more", parents=[common])
    sp.add_argument("ids", help="Comma-separated comment IDs")
    sp.add_argument("--post", default="", help="Parent post ID/URL for live Reddit morechildren")
    sp.set_defaults(func=_cmd_reddit)
    sp = rs.add_parser("user", parents=[common])
    sp.add_argument("username")
    sp.set_defaults(func=_cmd_reddit)
    for name in ("user-posts", "user-comments"):
        sp = rs.add_parser(name, parents=[common])
        sp.add_argument("username")
        sp.add_argument("--limit", type=int, default=15)
        sp.add_argument("--after", default="")
        sp.set_defaults(func=_cmd_reddit)

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    try:
        return int(args.func(args) or 0)
    except (x_client.XError, threads_client.ThreadsError, reddit_client.RedditError, ValueError) as exc:
        if getattr(args, "json", False):
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        else:
            print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
