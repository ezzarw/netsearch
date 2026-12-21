"""Dynamic cross-OS config, env file loader, TTL cache, and output helpers."""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path
from typing import Any


def skill_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def config_dir() -> Path:
    override = os.environ.get("NETSEARCH_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        return Path(base) / "netsearch"
    xdg = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "netsearch"


def cache_dir() -> Path:
    override = os.environ.get("NETSEARCH_CACHE_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "netsearch" / "cache"
    xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
    base = Path(xdg).expanduser() if xdg else Path.home() / ".cache"
    return base / "netsearch"


def ensure_private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(path, 0o700)
        except OSError:
            pass
    return path


def write_secret_file(path: Path, content: str) -> Path:
    ensure_private_dir(path.parent)
    path.write_text(content, encoding="utf-8")
    if os.name != "nt":
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return path


def read_env_value(env_path: Path, keys: tuple[str, ...]) -> str:
    for k in keys:
        val = os.environ.get(k, "").strip()
        if val:
            return val
    if not env_path.exists():
        return ""
    try:
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        if s.startswith("export "):
            s = s[7:].strip()
        k, v = s.split("=", 1)
        if k.strip() in keys:
            v = v.strip()
            if len(v) >= 2 and v[0] in ("'", '"') and v[-1] == v[0]:
                v = v[1:-1]
            return v.strip()
    return ""


def cache_get(key: str, ttl_seconds: int = 120) -> Any | None:
    if ttl_seconds <= 0 or os.environ.get("NETSEARCH_NO_CACHE") == "1":
        return None
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
    path = cache_dir() / f"{digest}.json"
    if not path.exists():
        return None
    try:
        if time.time() - path.stat().st_mtime > ttl_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def cache_set(key: str, value: Any) -> None:
    if os.environ.get("NETSEARCH_NO_CACHE") == "1":
        return
    try:
        cdir = cache_dir()
        cdir.mkdir(parents=True, exist_ok=True)
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:24]
        (cdir / f"{digest}.json").write_text(
            json.dumps(value, ensure_ascii=False), encoding="utf-8"
        )
    except OSError:
        pass


def clean_text(text: str | None, limit: int = 600) -> str:
    s = (text or "").replace("\r", " ").replace("\n", " ").strip()
    s = " ".join(s.split())
    if limit > 0 and len(s) > limit:
        return s[:limit].rstrip() + "…"
    return s


def log(msg: str) -> None:
    print(f"[netsearch] {msg}", file=sys.stderr, flush=True)


def emit(data: Any, as_json: bool = False, text: str | None = None) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    elif text is not None:
        print(text)
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))
