import sys
import inspect
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional


@dataclass
class Rule:
    type: str
    callback: Callable
    patterns: List[str] = field(default_factory=list)
    priority: int = 0
    fetch_type: str = "html"


def rule(typ: str, *patterns: str, priority: int = 0, fetch_type: str = "html"):
    def decorator(fn: Callable) -> Callable:
        rules = list(getattr(fn, "_crawl_rules", []))
        rules.append(Rule(type=typ, callback=fn, patterns=list(patterns), priority=priority, fetch_type=fetch_type))
        fn._crawl_rules = rules
        return fn
    return decorator


def on_start(fn: Callable) -> Callable:
    return rule("on_start")(fn)


def _pattern_rule(typ: str, patterns, priority: int = 0, fetch_type: str = "html"):
    if len(patterns) == 1 and callable(patterns[0]):
        return rule(typ, priority=priority, fetch_type=fetch_type)(patterns[0])

    def decorator(fn):
        return rule(typ, *patterns, priority=priority, fetch_type=fetch_type)(fn)
    return decorator


def index_page(*patterns: str, priority: int = 0, fetch_type: str = "html"):
    return _pattern_rule("index_page", patterns, priority, fetch_type)


def detail_page(*patterns: str, priority: int = 0, fetch_type: str = "html"):
    return _pattern_rule("detail_page", patterns, priority, fetch_type)


def parse(*patterns: str, priority: int = 0, fetch_type: str = "html"):
    return _pattern_rule("parse", patterns, priority, fetch_type)


class StopRequested(Exception):
    pass


class Response:
    def __init__(self, url: str, status: int, text: str, headers: Optional[Dict[str, str]] = None,
                 encoding: Optional[str] = None, task: Optional[dict] = None):
        self.url = url
        self.status = status
        self.text = text
        self.headers = headers or {}
        self.encoding = encoding
        self.task = task or {}

    @property
    def content(self) -> str:
        return self.text

    def selector(self):
        try:
            from bs4 import BeautifulSoup
        except ImportError:
            return None
        return BeautifulSoup(self.text, "html.parser")

    def json(self):
        import json as _json
        return _json.loads(self.text)

    def __str__(self) -> str:
        return f"<Response {self.status} {self.url}>"


class Task(dict):
    def __init__(self, url: str, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self["url"] = url

    @property
    def url(self) -> str:
        return self["url"]

    @property
    def type(self) -> str:
        return self.get("type", "index_page")


@dataclass
class Request:
    url: str
    callback: Optional[str] = None
    method: str = "GET"
    headers: Dict[str, str] = field(default_factory=dict)
    data: Optional[Any] = None
    priority: int = 0
    retries: int = 0
    meta: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def get(cls, url: str, callback: Optional[str] = None, **kwargs):
        return cls(url=url, callback=callback, method="GET", **kwargs)

    @classmethod
    def post(cls, url: str, callback: Optional[str] = None, **kwargs):
        return cls(url=url, callback=callback, method="POST", **kwargs)


@dataclass
class Result(dict):
    url: str = ""
    task_type: str = ""
    script: str = ""


class Spider:
    name = ""
    description = ""
    version = "1.0"
    domains: List[str] = []
    params: List[Dict[str, Any]] = []
    crawl_config: Dict[str, Any] = {}
    start_urls: List[str] = []
    auto_mode: bool = True
    cookie_url: str = ""
    output_config: Dict[str, Any] = {}

    @classmethod
    def collect_rules(cls) -> Dict[str, List[Rule]]:
        merged: Dict[str, Rule] = {}
        for klass in reversed(cls.__mro__):
            for attr in vars(klass).values():
                fn = attr.__func__ if isinstance(attr, (classmethod, staticmethod)) else attr
                for r in getattr(fn, "_crawl_rules", []) or []:
                    key = (klass.__name__, r.callback.__name__, r.type, tuple(r.patterns))
                    merged[str(key)] = Rule(type=r.type, callback=r.callback, patterns=r.patterns,
                                            priority=r.priority, fetch_type=r.fetch_type)
        found: Dict[str, List[Rule]] = {}
        for r in merged.values():
            found.setdefault(r.type, []).append(r)
        return found

    def _rule_holder(self, name: str) -> Optional[Rule]:
        for rules in self.__class__.collect_rules().values():
            for r in rules:
                if r.callback.__name__ == name:
                    return r
        return None

    def call_rule(self, rule_type: str, *args, **kwargs):
        rules = self.__class__.collect_rules().get(rule_type) or []
        name = None
        for r in rules:
            if r.callback.__name__ == rule_type:
                name = rule_type
                break
        if name is None:
            name = rules[0].callback.__name__ if rules else rule_type
        fn = getattr(self, name, None)
        if fn is None:
            raise AttributeError(f"回调未定义: {name}")
        return fn(*args, **kwargs)

    def resolve_auto(self, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        cfg = dict(self.crawl_config or {})
        cfg.update(self.output_config or {})
        out = {}
        for key in ("auto_download", "download_threads", "download_folder", "chunk_size"):
            val = cfg.get(key)
            if isinstance(val, str) and val.startswith("<<"):
                name = val.strip("<>")
                val = (params or {}).get(name, cfg.get(key + "_default"))
            out[key] = val
        return out

    @classmethod
    def meta(cls) -> Dict[str, Any]:
        return {
            "name": cls.name or cls.__name__,
            "description": cls.description,
            "version": cls.version,
            "domains": list(cls.domains or []),
            "download_domains": list(getattr(cls, "download_domains", None) or []),
    "cookie_url": cls.cookie_url,
            "params": list(cls.params or []),
            "crawl_config": dict(cls.crawl_config or {}),
            "start_urls": list(cls.start_urls or []),
            "auto_mode": bool(cls.auto_mode),
            "output_config": dict(cls.output_config or {}),
            "rules": [{"type": r.type, "patterns": r.patterns, "callback": r.callback.__name__}
                      for rs in cls.collect_rules().values() for r in rs],
        }

    @property
    def task_url(self) -> str:
        return ""


def join_url(base: str, href: str) -> str:
    from urllib.parse import urljoin
    return urljoin(base, href)


def request(*args, **kwargs) -> Request:
    if len(args) == 1 and isinstance(args[0], str):
        return Request(url=args[0], **kwargs)
    if len(args) >= 2 and isinstance(args[1], str):
        url = args[0]
        callback = args[1]
        return Request(url=url, callback=callback, **{k: v for k, v in kwargs.items() if k != "callback"})
    raise ValueError("无效的请求参数")


def tasks(url: str, typ: str = "index_page", **kwargs) -> Task:
    return Task(url=url, type=typ, **kwargs)


def is_compiled_script(path: str) -> bool:
    low = (path or "").lower()
    return low.endswith((".so", ".pyd")) or low.endswith(".cpython-")


def script_base_id(path: str) -> str:
    fn = os.path.basename(path or "")
    low = fn.lower()
    if low.endswith(".py"):
        return fn[:-3]
    for ext in (".pyd", ".so"):
        if low.endswith(ext):
            return fn[: -len(ext)].split(".")[0]
    return os.path.splitext(fn)[0]


def import_script_module(script_path: str, script_name: Optional[str] = None):
    import importlib.util
    if is_compiled_script(script_path):
        name = script_base_id(script_path)
        spec = importlib.util.spec_from_file_location(name, script_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"无法加载脚本: {script_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    name = script_name or ("crawl_script_" + script_base_id(script_path))
    spec = importlib.util.spec_from_file_location(name, script_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"无法加载脚本: {script_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def discover_spiders(module) -> List[type]:
    found: List[type] = []
    for _, obj in vars(module).items():
        if inspect.isclass(obj) and issubclass(obj, Spider) and obj is not Spider:
            if obj.__module__ == module.__name__:
                found.append(obj)
    return found


def script_meta(script_path: str) -> Dict[str, Any]:
    info: Dict[str, Any] = {
        "path": os.path.abspath(script_path),
        "name": script_base_id(script_path),
        "title": "",
        "description": "",
        "version": "",
        "domains": [],
        "download_domains": [],
        "cookie_url": "",
        "params": [],
        "crawl_config": {},
        "start_urls": [],
        "auto_mode": True,
        "output_config": {},
        "rules": [],
        "error": "",
    }
    try:
        module = import_script_module(script_path)
        spiders = discover_spiders(module)
        if not spiders:
            info["error"] = "未找到 Spider 子类"
            return info
        spider = spiders[0]
        meta = spider.meta()
        info.update({
            "title": meta["name"],
            "description": meta["description"],
            "version": meta["version"],
            "domains": meta["domains"],
            "download_domains": meta.get("download_domains", []),
            "cookie_url": meta.get("cookie_url", ""),
            "params": meta["params"],
            "crawl_config": meta["crawl_config"],
            "start_urls": meta["start_urls"],
            "auto_mode": meta["auto_mode"],
            "output_config": meta["output_config"],
            "rules": meta["rules"],
            "spider": spider.__name__,
        })
    except Exception as e:
        info["error"] = f"{type(e).__name__}: {e}"
    return info


_crawl_dir = ""


def get_crawl_dir() -> str:
    import platform
    if _crawl_dir:
        os.makedirs(_crawl_dir, exist_ok=True)
        return _crawl_dir
    if platform.system() == "Windows":
        base = os.path.join(os.getenv("APPDATA", ""), "Nodanium")
    else:
        base = os.path.join(os.path.expanduser("~"), ".Nodanium")
    path = os.path.join(base, "crawl")
    os.makedirs(path, exist_ok=True)
    return path


def get_scripts_dir() -> str:
    if getattr(sys, "frozen", False) or globals().get("__compiled__"):
        base = os.path.dirname(os.path.abspath(sys.argv[0]))
        cand = os.path.join(base, "scripts")
        cand2 = os.path.join(os.path.dirname(base), "scripts")
        for p in (cand, cand2):
            if os.path.isdir(p):
                return p
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts")
    os.makedirs(path, exist_ok=True)
    return path


def install_script(src_path: str, scripts_dir: Optional[str] = None) -> Dict[str, Any]:
    import shutil
    if not src_path or not os.path.isfile(src_path):
        raise ValueError("脚本文件不存在")
    fn = os.path.basename(src_path)
    if not fn.lower().endswith(".py"):
        raise ValueError("仅支持 .py 脚本")
    if fn.startswith("_"):
        raise ValueError("脚本名不能以下划线开头")
    root = scripts_dir or get_scripts_dir()
    os.makedirs(root, exist_ok=True)
    dest = os.path.join(root, fn)
    if os.path.abspath(src_path) != os.path.abspath(dest):
        if os.path.exists(dest):
            raise FileExistsError(f"脚本已存在: {fn}")
        shutil.copy2(src_path, dest)
    info = script_meta(dest)
    if info.get("error"):
        if os.path.abspath(src_path) != os.path.abspath(dest):
            try:
                os.remove(dest)
            except Exception:
                pass
        raise ValueError(info["error"])
    return info


def uninstall_script(script_id: str, scripts_dir: Optional[str] = None) -> bool:
    root = scripts_dir or get_scripts_dir()
    removed = False
    try:
        names = os.listdir(root)
    except Exception:
        names = []
    for fn in names:
        if script_base_id(fn) != script_id:
            continue
        low = fn.lower()
        if not (low.endswith((".py", ".so", ".pyd")) or _SO_TAG in low):
            continue
        try:
            os.remove(os.path.join(root, fn))
            removed = True
        except Exception:
            pass
    return removed


_EXT_SUFFIX = __import__("importlib.machinery", fromlist=["EXTENSION_SUFFIXES"]).EXTENSION_SUFFIXES
_SO_TAG = ".cpython-"


def list_scripts(scripts_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    root = scripts_dir or get_scripts_dir()
    items: List[Dict[str, Any]] = []
    if not os.path.isdir(root):
        return items
    names = sorted(os.listdir(root))
    seen = set()
    for fn in names:
        low = fn.lower()
        if fn.startswith("_"):
            continue
        is_py = low.endswith(".py")
        is_so = low.endswith(".so") or low.endswith(".pyd") or _SO_TAG in low
        if not (is_py or is_so):
            continue
        path = os.path.join(root, fn)
        if not os.path.isfile(path):
            continue
        sid = script_base_id(fn)
        if is_so and (sid + ".py") in names:
            continue
        if sid in seen:
            continue
        seen.add(sid)
        info = script_meta(path)
        info["id"] = sid
        info["compiled"] = is_so
        items.append(info)
    return items
