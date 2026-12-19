import heapq
import inspect
import json
import logging
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from CrawlFramework import Request, Response, Rule, Spider, StopRequested, Task

log = logging.getLogger("CrawlEngine")


def _compile_patterns(patterns: List[str]):
    compiled = []
    for p in patterns or []:
        try:
            compiled.append(re.compile(p))
        except re.error:
            compiled.append(re.compile(re.escape(p)))
    return compiled


class CrawlEngine:
    def __init__(self, spider: Spider, params: Optional[Dict[str, Any]] = None,
                 config: Optional[Dict[str, Any]] = None,
                 fetch_fn: Optional[Callable] = None,
                 on_log: Optional[Callable[[str], None]] = None,
                 on_result: Optional[Callable[[Dict[str, Any]], None]] = None,
                 on_status: Optional[Callable[[Dict[str, Any]], None]] = None):
        self.spider = spider
        self.params = dict(params or {})
        try:
            spider.current_params = dict(self.params)
        except Exception:
            pass
        self.config = {
            "concurrency": 4,
            "delay_secs": 0.3,
            "timeout": 15,
            "max_retries": 2,
            "retry_delay": 1.0,
            "max_pages": 0,
            "headers": {},
        }
        for src in (getattr(spider, "crawl_config", None) or {}, config or {}):
            self.config.update(src)
        self.fetch_fn = fetch_fn or self._default_fetch
        self.on_log = on_log or (lambda msg: log.info(msg))
        self.on_result = on_result or (lambda item: None)
        self.on_status = on_status or (lambda st: None)
        self.rules = spider.collect_rules()
        self._compiled: Dict[str, List] = {}
        for typ, rules in self.rules.items():
            self._compiled[typ] = [(r, _compile_patterns(r.patterns)) for r in rules]
        self._queue_cond = threading.Condition()
        self._queue: List = []
        self._seq = 0
        self._inflight = 0
        self._seen: set = set()
        self._stop = False
        self._session = None
        self._cookie_text = ""
        self.request_count = 0
        self.result_count = 0
        self.link_count = 0
        self._inflight_lock = threading.Lock()

    def log(self, msg: str) -> None:
        try:
            self.on_log(msg)
        except Exception:
            pass

    def stop(self) -> None:
        self._stop = True
        with self._queue_cond:
            self._queue_cond.notify_all()
        try:
            if self._session is not None:
                self._session.close()
        except Exception:
            pass

    @property
    def stopped(self) -> bool:
        return self._stop

    def _session_get(self):
        if self._session is None:
            import requests
            self._session = requests.Session()
        return self._session

    def _default_fetch(self, req: Request, headers: Dict[str, str], timeout: float) -> Response:
        session = self._session_get()
        resp = session.request(req.method, req.url, headers=headers, data=req.data, timeout=timeout,
                               cookies=getattr(self, "_cookies", None) or None)
        return Response(resp.url, resp.status_code, resp.text, dict(resp.headers), resp.encoding, task={"request": req})

    def _make_headers(self, req: Request) -> Dict[str, str]:
        headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) NodaniumCrawl/1.0"}
        headers.update(self.config.get("headers") or {})
        headers.update(req.headers or {})
        return headers

    def _extract_title(self, html: str) -> str:
        m = re.search(r"<title[^>]*>(.*?)</title>", html or "", re.I | re.S)
        return re.sub(r"\s+", " ", m.group(1)).strip() if m else ""

    def run(self) -> Dict[str, Any]:
        self.log(f"引擎启动: {getattr(self.spider, 'name', self.spider.__class__.__name__)} 并发={self.config['concurrency']} 延迟={self.config['delay_secs']}s")
        try:
            self._enqueue_start()
            workers = []
            n = max(1, int(self.config.get("concurrency") or 1))
            for i in range(n):
                t = threading.Thread(target=self._worker, name=f"crawl-worker-{i}", daemon=True)
                t.start()
                workers.append(t)
            for t in workers:
                while t.is_alive():
                    t.join(0.5)
            final = "stopped" if self._stop else "done"
            self.on_status({"status": final, "requests": self.request_count, "results": self.result_count, "links": self.link_count})
            self.log(f"引擎结束: {final} 请求={self.request_count} 结果={self.result_count} 链接={self.link_count}")
            return {"status": final, "requests": self.request_count, "results": self.result_count, "links": self.link_count}
        except Exception as e:
            self.log(f"引擎异常: {type(e).__name__}: {e}")
            self.on_status({"status": "error", "error": f"{type(e).__name__}: {e}",
                            "requests": self.request_count, "results": self.result_count, "links": self.link_count})
            return {"status": "error", "error": f"{type(e).__name__}: {e}",
                    "requests": self.request_count, "results": self.result_count, "links": self.link_count}

    def _enqueue_start(self) -> None:
        urls: List[str] = []
        for u in self.params.get("start_urls") or []:
            urls.append(u)
        if self.params.get("start_url") or self.params.get("url"):
            urls.append(self.params.get("start_url") or self.params.get("url"))
        for u in getattr(self.spider, "start_urls", None) or []:
            urls.append(u)
        use_rule = (not urls) or bool(self.spider.params)
        if self.rules.get("on_start") and use_rule:
            try:
                out = self._call("on_start", self.params)
            except Exception as e:
                self.log(f"on_start 异常: {e}")
                out = None
            produced = False
            if out is not None:
                if isinstance(out, dict) and "url" in out and "type" not in out and "callback" not in out:
                    produced = False
                elif inspect.isgenerator(out) or hasattr(out, "__next__"):
                    for t in out:
                        self._dispatch_item(t)
                    produced = True
                else:
                    for t in (out if isinstance(out, (list, tuple)) else [out]):
                        self._dispatch_item(t)
                    produced = True
            if produced:
                return
        for u in urls:
            if u:
                self._push(Request(url=u, callback=None))
        self.log(f"起始请求 {len(urls)} 条")

    def _dispatch_item(self, item: Any) -> None:
        if item is None:
            return
        if inspect.isgenerator(item) or hasattr(item, "__next__"):
            for sub in item:
                self._dispatch_item(sub)
            return
        if isinstance(item, Request):
            self._push(item)
        elif isinstance(item, dict) and "links" in item and isinstance(item["links"], list):
            for link in item["links"]:
                if isinstance(link, dict) and link.get("url"):
                    self._emit_link(link)
                elif isinstance(link, str):
                    self._emit_link({"url": link})
        elif isinstance(item, dict) and "data" in item:
            self._emit_result(item)
        elif isinstance(item, dict) and "url" in item:
            self._push(Request(url=item["url"], callback=item.get("callback"),
                                meta={**item, "type": item.get("type", "index_page")}))
        elif isinstance(item, str):
            if item.startswith(("http://", "https://")):
                self._push(Request(url=item, callback="index_page"))
            elif item:
                self.log(item)

    def _emit_result(self, item: Dict[str, Any]) -> None:
        payload = {"kind": "data", "url": item.get("url", ""), "data": item.get("data", {})}
        try:
            self.on_result(payload)
        except Exception as e:
            self.log(f"结果回调异常: {e}")
        self.result_count += 1

    def _emit_link(self, link: Dict[str, Any]) -> None:
        url = link.get("url")
        if not url:
            return
        payload = {"kind": "link", "url": url,
                   "data": {"url": url, "title": link.get("title", ""), "filename": link.get("title", "")}}
        try:
            self.on_result(payload)
        except Exception as e:
            self.log(f"链接回调异常: {e}")
        self.link_count += 1

    def _push(self, req: Request) -> None:
        if not req.url:
            return
        if req.url in self._seen:
            return
        max_pages = int(self.config.get("max_pages") or 0)
        if max_pages and self.request_count + len(self._queue) >= max_pages:
            return
        self._seen.add(req.url)
        self._seq += 1
        with self._queue_cond:
            heapq.heappush(self._queue, (-int(req.priority or 0), self._seq, req))
            self._queue_cond.notify()

    def _pop(self) -> Optional[Request]:
        while True:
            with self._queue_cond:
                if self._stop:
                    raise StopRequested()
                if self._queue:
                    self._inflight += 1
                    return heapq.heappop(self._queue)[2]
                if self._inflight == 0:
                    self._queue_cond.notify_all()
                    return None
                self._queue_cond.wait(0.2)

    def _worker(self) -> None:
        try:
            while not self._stop:
                req = self._pop()
                if req is None:
                    return
                try:
                    self._process(req)
                except StopRequested:
                    return
                except Exception as e:
                    self.log(f"请求处理异常 {req.url}: {type(e).__name__}: {e}")
                finally:
                    with self._queue_cond:
                        self._inflight -= 1
                        self._queue_cond.notify_all()
                delay = float(self.config.get("delay_secs") or 0)
                if delay > 0 and not self._stop:
                    time.sleep(delay)
        except Exception as e:
            self.log(f"工作线程异常: {type(e).__name__}: {e}")

    def _callback_name(self, req: Request, rule_type: str) -> Optional[str]:
        if req.callback and req.callback != "on_start":
            return req.callback
        types = [rule_type]
        if rule_type != "index_page":
            types.append("index_page")
        types.append("parse")
        for t in types:
            for r, pats in self._compiled.get(t) or []:
                if not pats or any(p.search(req.url) for p in pats):
                    return r.callback.__name__
        return None

    def _process(self, req: Request) -> None:
        cb_name = self._callback_name(req, req.meta.get("type", "index_page"))
        max_retries = int(self.config.get("max_retries") or 0)
        attempt = 0
        while not self._stop:
            try:
                task_dict = {"url": req.url, "type": req.meta.get("type", "index_page") if req.meta else "index_page",
                             "request": req, "meta": req.meta or {}}
                resp = self.fetch_fn(Request(url=req.url, callback=req.callback, method=req.method,
                                             headers=req.headers, data=req.data, meta=req.meta),
                                     self._make_headers(req), float(self.config.get("timeout") or 15))
                try:
                    resp.task = task_dict
                except Exception:
                    pass
                status = getattr(resp, "status", None) or getattr(resp, "status_code", None)
                if status is None:
                    m = re.match(r"<Response (\d{3}) ", str(resp))
                    status = int(m.group(1)) if m else 200
                if status and int(status) >= 400 and int(status) < 600:
                    if int(status) in (403, 429) and not self.config.get("fail_on_http"):
                        self.log(f"HTTP {status}，回调处理: {req.url}")
                    else:
                        raise RuntimeError(f"HTTP {status}")
                self.request_count += 1
                self._invoke(cb_name, resp, req)
                return
            except Exception as e:
                if self._stop:
                    raise StopRequested()
                attempt += 1
                if attempt <= max_retries:
                    self.log(f"重试 {attempt}/{max_retries} {req.url}: {e}")
                    time.sleep(float(self.config.get("retry_delay") or 1.0))
                    continue
                self.log(f"请求失败 {req.url}: {e}")
                return

    def _call(self, name: str, *args):
        rules = self.rules.get(name)
        if rules:
            fn = getattr(self.spider, rules[0].callback.__name__, None)
            if fn is not None:
                return fn(*args)
        holder = self.spider._rule_holder(name)
        if holder is not None:
            fn = getattr(self.spider, holder.callback.__name__, None)
            if fn is not None:
                return fn(*args)
        raise AttributeError(f"回调未定义: {name}")

    def _invoke(self, cb_name: Optional[str], resp: Response, req: Request) -> None:
        if not cb_name:
            return
        if cb_name not in getattr(self.spider, "_RESERVED", ()) and not callable(getattr(self.spider, cb_name, None)) \
                and self.spider._rule_holder(cb_name) is None:
            cb_name = self._callback_name(req, "index_page")
        try:
            out = self._call(cb_name, resp)
        except Exception as e:
            import traceback
            self.log(f"回调异常 {cb_name}: {e}\\n{traceback.format_exc(limit=3)}")
            return
        if out is None:
            return
        if isinstance(out, (dict, Request, str)):
            out = [out]
        for item in out:
            if item is None:
                continue
            try:
                self._dispatch_item(item)
            except Exception as e:
                self.log(f"产出处理异常: {e}")
