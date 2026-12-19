import argparse
import json
import logging
import os
import queue as _queue
import sys
import threading
import time
import traceback
from datetime import datetime

from CrawlEngine import CrawlEngine
import CrawlFramework
from CrawlFramework import discover_spiders, import_script_module
from CrawlStore import CrawlStore


import signal
_STOP_FLAG = {"stop": False}


def _handle_stop(signum=None, frame=None) -> None:
    _STOP_FLAG["stop"] = True


def install_signal_handlers() -> None:
    try:
        signal.signal(signal.SIGINT, _handle_stop)
        if hasattr(signal, "SIGTERM"):
            signal.signal(signal.SIGTERM, _handle_stop)
    except Exception:
        pass


def _emit(event: dict) -> None:
    try:
        sys.stdout.write("@@EVENT@@" + json.dumps(event, ensure_ascii=False, default=str) + "\n")
        sys.stdout.flush()
    except Exception:
        pass


def _setup_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    if os.name == "nt" and not sys.stdout.encoding or (sys.stdout.encoding or "").lower() not in ("utf-8", "utf8"):
        try:
            sys.stdout.reconfigure(encoding="utf-8")
            sys.stderr.reconfigure(encoding="utf-8")
        except Exception:
            pass
    if sys.stdin is not None:
        try:
            sys.stdin.reconfigure(encoding="utf-8")
        except Exception:
            pass


def run_task(script_path: str, params: dict, config: dict, task_id: int = 0, trigger: str = "manual",
             script_id: str = "", db_path: str = "", log_file: str = "") -> int:
    if db_path:
        CrawlFramework._crawl_dir = os.path.dirname(os.path.abspath(db_path))
    store = CrawlStore(db_path or None)
    sid = script_id or os.path.splitext(os.path.basename(script_path))[0]
    os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True) if log_file else None
    logger = logging.getLogger("crawl.runner")
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        logger.removeHandler(h)
        h.close()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%H:%M:%S")
    if log_file:
        fh = logging.FileHandler(log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    if not hasattr(sys.stdout, "crawl_silent"):
        sh = logging.StreamHandler(sys.stdout)
        sh.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(sh)
    logger.propagate = False

    def on_log(msg: str) -> None:
        line = str(msg)
        logger.info(line)
        if not log_file:
            _emit({"type": "log", "message": line})

    task_id = task_id or store.create_task(sid, "", trigger=trigger, params=params, log_file=log_file)
    store.update_task(task_id, status="running", log_file=log_file)
    _emit({"type": "started", "task_id": task_id, "script": sid})
    try:
        module = import_script_module(script_path, "crawl_script_" + sid)
        spiders = discover_spiders(module)
        if not spiders:
            raise RuntimeError("未找到 Spider 子类")
        spider_cls = spiders[0]
        spider = spider_cls()
        session = None
        engine_cookie = ""
        base_url = str(getattr(spider, "cookie_url", "") or "")
        if not base_url:
            urls0 = getattr(spider, "start_urls", None) or []
            base_url = str(urls0[0]) if urls0 else "https://api.bilibili.com"
        try:
            import requests
            import CrawlCookies
            session = requests.Session()
            text = CrawlCookies.resolve_cookie_text(base_url)
            for part in text.split(";"):
                part = part.strip()
                if "=" in part:
                    k, _, v = part.partition("=")
                    session.cookies.set(k.strip(), v.strip())
            if text:
                on_log("已加载组合 Cookie（首选项+站点规则+抓取库）")
                engine_cookie = text
            else:
                engine_cookie = ""
        except Exception:
            session = None

        engine = CrawlEngine(spider, params=params, config=config, on_log=on_log, on_result=None, on_status=None)
        if session is not None:
            engine._session = session
        engine._cookie_text = engine_cookie
        result_q: "_queue.Queue" = _queue.Queue()

        def on_result(item: dict) -> None:
            result_q.put(item)

        engine.on_result = on_result

        def stop_watcher() -> None:
            while not _STOP_FLAG["stop"]:
                time.sleep(0.3)
            engine.stop()

        threading.Thread(target=stop_watcher, daemon=True).start()
        status_holder = {"status": "running"}

        def on_status(st: dict) -> None:
            status_holder.update(st)
            _emit({"type": "status", **st})

        engine.on_status = on_status

        def flusher() -> None:
            while True:
                try:
                    item = result_q.get(timeout=0.5)
                except _queue.Empty:
                    if status_holder.get("status") != "running":
                        return
                    continue
                try:
                    store.add_results(task_id, sid, [item], kind=item.get("kind", "data"))
                    data = item.get("data") or {}
                    _emit({"type": "result", "kind": item.get("kind"), "url": item.get("url", ""),
                           "title": data.get("title", "") if isinstance(data, dict) else ""})
                except Exception as e:
                    on_log(f"结果入库失败: {e}")

        t = threading.Thread(target=flusher, daemon=True)
        t.start()
        outcome = engine.run()
        flusher_done = False
        for _ in range(20):
            t.join(0.25)
            if not t.is_alive():
                flusher_done = True
                break
        store.update_task(task_id, status=outcome.get("status", "done"),
                          finished_at=datetime.now().isoformat(timespec="seconds"),
                          request_count=engine.request_count, result_count=engine.result_count,
                          error=outcome.get("error", ""))
        try:
            if session is not None:
                url0 = base_url or params.get("start_url") or (getattr(spider, "start_urls", None) or [""])[0]
                ck = {c.name: c.value for c in session.cookies}
                if url0 and ck:
                    store.save_cookies(str(url0), ck)
        except Exception:
            pass
        _emit({"type": "finished", "task_id": task_id, "status": outcome.get("status", "done"),
               "requests": engine.request_count, "results": engine.result_count, "links": engine.link_count,
               "error": outcome.get("error", "")})
        return 0
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"
        logger.error(msg)
        logger.error(traceback.format_exc(limit=5))
        store.update_task(task_id, status="error", finished_at=datetime.now().isoformat(timespec="seconds"), error=msg)
        _emit({"type": "finished", "task_id": task_id, "status": "error", "error": msg})
        return 1


def main() -> int:
    _setup_stdio()
    install_signal_handlers()
    parser = argparse.ArgumentParser()
    parser.add_argument("--script", required=True)
    parser.add_argument("--script-id", default="")
    parser.add_argument("--task-id", type=int, default=0)
    parser.add_argument("--params", default="{}")
    parser.add_argument("--config", default="{}")
    parser.add_argument("--trigger", default="manual")
    parser.add_argument("--db", default="")
    parser.add_argument("--log-file", default="")
    args = parser.parse_args()
    try:
        params = json.loads(args.params or "{}")
    except Exception:
        params = {}
    try:
        config = json.loads(args.config or "{}")
    except Exception:
        config = {}
    _STOP_FLAG["stop"] = False
    return run_task(args.script, params, config, task_id=args.task_id, trigger=args.trigger,
                    script_id=args.script_id, db_path=args.db, log_file=args.log_file)


if __name__ == "__main__":
    sys.exit(main())
