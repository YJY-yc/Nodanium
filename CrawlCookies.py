import os
import platform
from typing import Dict, Optional
from urllib.parse import urlparse


def _data_folder() -> str:
    if platform.system() == "Windows":
        return os.path.join(os.getenv("APPDATA", ""), "Nodanium")
    return os.path.join(os.path.expanduser("~"), ".Nodanium")


def get_prefs_cookie(data=None) -> str:
    try:
        import SiteHeaders
        data = data if data is not None else SiteHeaders._load_data()
    except Exception:
        return ""
    return str(data.get("default_cookie") or "")


def _domain_matches(rule_domain: str, host: str) -> bool:
    if not rule_domain or not host:
        return False
    try:
        import SiteHeaders
        return SiteHeaders._matches(rule_domain, host, SiteHeaders._domain_root(host))
    except Exception:
        parts = [p.strip().lower() for p in rule_domain.split(",") if p.strip()]
        return any(host == p or host.endswith("." + p.lstrip("*.")) for p in parts)


def get_rule_cookie(url: str, data=None) -> str:
    try:
        import SiteHeaders
        data = data if data is not None else SiteHeaders._load_data()
    except Exception:
        return ""
    host = _host_of(url)
    for rule in data.get("rules", []) or []:
        if not isinstance(rule, dict) or not rule.get("enabled", True):
            continue
        if _domain_matches(rule.get("domain", ""), host) and rule.get("cookie"):
            return str(rule.get("cookie") or "")
    return ""


def _host_of(url: str) -> str:
    u = (url or "").strip()
    return urlparse(u).hostname or ""


def get_store_cookie(url: str, db_path: Optional[str] = None) -> str:
    try:
        from CrawlStore import CrawlStore
        store = CrawlStore(db_path) if db_path else CrawlStore()
        cookies = store.get_cookies(url)
        return "; ".join(f"{k}={v}" for k, v in cookies.items())
    except Exception:
        return ""


def resolve_cookie_text(url: str, db_path: Optional[str] = None) -> str:
    try:
        import SiteHeaders
        data = SiteHeaders._load_data()
    except Exception:
        data = {}
    parts = [get_prefs_cookie(data), get_rule_cookie(url, data), get_store_cookie(url, db_path)]
    seen = {}
    for text in parts:
        for part in str(text or "").split(";"):
            part = part.strip()
            if "=" in part:
                k, _, v = part.partition("=")
                seen[k.strip()] = v.strip()
    return "; ".join(f"{k}={v}" for k, v in seen.items())


def get_login_mid(url: str = "https://api.bilibili.com", db_path: Optional[str] = None) -> str:
    import json
    import re
    text = resolve_cookie_text(url, db_path)
    for k, v in _parse_cookie_dict(text).items():
        if k == "DedeUserID" and v:
            return str(v)
        if k == "bili_jct":
            continue
    try:
        import requests
        headers = _cookie_headers(text)
        if headers.get("Cookie"):
            r = requests.get("https://api.bilibili.com/x/web-interface/nav", headers=headers, timeout=10)
            data = r.json().get("data") or {}
            mid = data.get("mid")
            if mid:
                return str(mid)
    except Exception:
        pass
    return ""


def _parse_cookie_dict(text: str) -> Dict[str, str]:
    out = {}
    for part in str(text or "").split(";"):
        part = part.strip()
        if "=" in part:
            k, _, v = part.partition("=")
            out[k.strip()] = v.strip()
    return out


def _cookie_headers(cookie_text: str) -> Dict[str, str]:
    headers = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
               "Referer": "https://www.bilibili.com/"}
    if cookie_text:
        headers["Cookie"] = cookie_text
    return headers
