# Copyright (c) 2023-2026 YUJY(YJY-yc)
# This file is licensed under the MIT License.
# SPDX-License-Identifier: MIT
import wx
import threading
import requests
import os
import time
import random
import string
import gc
import json
import zipfile
import shutil
import tempfile
import platform
import logging
import subprocess
from io import BytesIO
import urllib3
import ssl
from queue import Queue
from dataclasses import dataclass
from typing import List, Dict, Tuple, Optional, Any, Iterable

# 网络警告屏蔽
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
ssl._create_default_https_context = ssl._create_unverified_context


DEFAULT_TIMEOUT = 240

CONNECT_TIMEOUT = 10
GLOBAL_STALL_TIMEOUT = 120

READ_STALL_TIMEOUT = 30
default_retry = 100  #重试次数
DEFAULT_RETRY = default_retry
GRID_CELL_SIZE = 12
NDF_SUFFIX = ".ndf"
PROGRESS_JSON_NAME = "download_progress.json"


class RangeUnsupported(Exception):
    """服务器不支持分片 Range 请求（返回 200 而非 206）"""
    pass


# -------------------------- 退出清理登记表 --------------------------
_ctx_registry = []
_registry_lock = threading.RLock()


def register_context(ctx) -> None:
    with _registry_lock:
        if ctx not in _ctx_registry:
            _ctx_registry.append(ctx)


def unregister_context(ctx) -> None:
    with _registry_lock:
        if ctx in _ctx_registry:
            _ctx_registry.remove(ctx)


def snapshot_contexts() -> list:
    with _registry_lock:
        return list(_ctx_registry)


def register_thread(thread) -> None:
    try:
        thread._nd_registered = True
    except Exception:
        pass


def snapshot_threads() -> list:
    with _registry_lock:
        return [t for t in threading.enumerate() if getattr(t, "_nd_registered", False)]


def _download_thread_idle() -> int:
    count = 0
    for ctx in snapshot_contexts():
        stop_ev = getattr(ctx, 'stop_event', None)
        if stop_ev is not None and stop_ev.is_set():
            continue
        if ctx.download_completed:
            continue
        chunks = ctx.chunk_task_list or []
        if chunks and all(t.finished for t in chunks):
            continue
        count += 1
    return count
try:
    import Shutdown as _Shutdown
    _Shutdown.add_activity_source(_download_thread_idle)
except Exception:
    pass


def get_download_process_dir():
    """获取下载进度文件的缓存目录（跨平台）。
    进度 JSON 统一存放在程序数据缓存目录下的 DownloadProcess 子目录，
    避免散落在用户保存路径中。
    """
    if platform.system() == "Windows":
        base = os.path.join(os.getenv('APPDATA', ''), "Nodanium")
    else:
        base = os.path.join(os.path.expanduser("~"), ".Nodanium")
    proc_dir = os.path.join(base, "DownloadProcess")
    try:
        os.makedirs(proc_dir, exist_ok=True)
    except Exception:
        pass
    return proc_dir

# -------------------------- 数据结构定义 --------------------------
@dataclass
class ChunkTask:
    """分片任务结构体（调度池单元）"""
    chunk_idx: int                  # 分片索引
    start_byte: int                 # 分片起始偏移
    end_byte: int                   # 分片结束偏移
    finished: bool = False          # 是否完成
    failed: bool = False            # 是否重试耗尽失败
    downloaded: int = 0             # 已下载
    task_buffer: Optional[BytesIO] = None  #内存缓冲
    chunk_lock: Optional[threading.Lock] = None  # 分片写入锁

@dataclass
class DownloadCtx:
    """全局下载上下文（跨线程共享数据，锁保护）"""
    url: str
    save_path: str
    filename: str
    jobs: int
    chunk_size: int
    headers: Dict[str, str]
    cache_mb: float
    run_after: Optional[str]
    disable_ssl: bool
    completion_callback: Optional[Any]
    uuid: str = "" 
    speed_unit: str = "MB/s"
    original_url: str = ""   # 最初的未处理下载链接
    file_total_size: int = 0
    total_downloaded: int = 0
    chunk_task_list: Optional[List[ChunkTask]] = None
    task_queue: Optional[Queue] = None
    stop_event: Optional[threading.Event] = None
    global_lock: Optional[threading.Lock] = None
    file_write_lock: Optional[threading.Lock] = None   # 跨分片文件写锁
    file_obj: Optional[Any] = None   # 标准文件对象
    last_speed_calc_ts: float = 0.0
    last_total_bytes: int = 0
    start_ts: float = 0.0
    ndf_progress_path: str = ""
    ui_frame: Optional[Any] = None
    original_ndf_path: str = ""
    ndf_extracted_dir: str = ""
    download_completed: bool = False
    _completion_handled: bool = False
    _resume_json_path: str = ""
    pause_requested: bool = False
    # -------------------------- 限速（全局限流，0 表示不限速） --------------------------
    speed_limit_bps: float = 0.0       # 全局最大下载速度（字节/秒），0=不限速
    rate_lock: Optional[threading.Lock] = None
    rate_last_refill: float = 0.0
    # -------------------------- curl 兜底后端 --------------------------
    use_curl: bool = False             # 改用 curl 子进程下载（绕 TLS 指纹封锁）
    active_curl_procs: Optional[Any] = None
    # -------------------------- 磁盘空间检测 --------------------------
    disk_space_error: str = ""
    disk_lock: Optional[threading.Lock] = None
    last_disk_check_ts: float = 0.0
    disk_space_warning: str = ""

# -------------------------- curl 兜底后端（绕 TLS 指纹封锁） --------------------------
CURL_PROBE_TIMEOUT = 8
PROBE_RETRY_TIMES = 3
PROBE_RETRY_DELAY = 2
PROBE_RETRY_STATUS = (403, 429, 503)
CURL_SPEED_TIME = 30
CURL_SPEED_LIMIT = 1
CURL_STDERR_LIMIT = 4096


def find_curl_binary() -> str:
    try:
        return shutil.which("curl") or ""
    except Exception:
        return ""


CURL_BINARY = find_curl_binary()


def curl_available() -> bool:
    return bool(CURL_BINARY)


def _curl_headers_args(headers: Dict[str, str], extra: Optional[Dict[str, str]] = None) -> List[str]:
    args: List[str] = []
    merged = dict(headers or {})
    if extra:
        merged.update(extra)
    for k, v in merged.items():
        if k is None or v is None:
            continue
        args += ["-H", f"{k}: {v}"]
    return args


def _parse_content_range_total(header_blob: str) -> int:
    for line in header_blob.splitlines():
        if line.lower().startswith("content-range:"):
            value = line.split(":", 1)[1].strip()
            if "/" in value:
                total = value.rsplit("/", 1)[1].strip()
                if total.isdigit():
                    return int(total)
    return 0


def _parse_content_length(header_blob: str) -> int:
    total = 0
    for line in header_blob.splitlines():
        if line.lower().startswith("content-length:"):
            value = line.split(":", 1)[1].strip()
            if value.isdigit():
                total = int(value)
    return total


def curl_probe(url: str, headers: Dict[str, str], disable_ssl: bool = False,
               timeout: int = CURL_PROBE_TIMEOUT) -> Dict[str, Any]:
    """用 curl 请求首字节，解析状态码 / 最终 URL / 总大小。"""
    result: Dict[str, Any] = {"ok": False, "status": 0, "final_url": "", "total_size": 0, "error": ""}
    if not curl_available():
        result["error"] = "curl 不可用"
        return result

    marker = "__ND_CURL__"
    write_out = marker + "%{http_code}|%{url_effective}|%{size_download}"
    args = [CURL_BINARY, "-s", "-L", "-o", os.devnull,
            "--connect-timeout", str(min(CONNECT_TIMEOUT, timeout)),
            "--max-time", str(timeout), "-r", "0-0", "-D", "-",
            "-w", write_out]
    if disable_ssl:
        args.append("-k")
    args += _curl_headers_args(headers)
    args.append(url)

    try:
        proc = subprocess.run(args, capture_output=True, timeout=timeout + 5)
    except subprocess.TimeoutExpired:
        result["error"] = "curl 探测超时"
        return result
    except Exception as e:
        result["error"] = str(e)
        return result

    out = proc.stdout.decode("utf-8", "replace")
    err = proc.stderr.decode("utf-8", "replace")
    parts_split = out.rsplit(marker, 1)
    meta = parts_split[-1] if len(parts_split) == 2 else ""
    header_blob = parts_split[0] if len(parts_split) == 2 else out

    code = 0
    final_url = ""
    if meta:
        fields = meta.split("|")
        try:
            code = int(fields[0])
        except Exception:
            code = 0
        if len(fields) > 1:
            final_url = fields[1].strip()

    if code == 0:
        result["error"] = (err.strip() or "curl 未返回状态码")[:300]
        return result

    result["status"] = code
    result["final_url"] = final_url
    result["ok"] = code < 400
    result["total_size"] = _parse_content_range_total(header_blob)
    if not result["total_size"] and code == 200:
        result["total_size"] = _parse_content_length(header_blob)
    return result


def _build_curl_base(ctx: DownloadCtx) -> List[str]:
    args = [CURL_BINARY, "-s", "-L", "-f",
            "--connect-timeout", str(CONNECT_TIMEOUT),
            "--speed-time", str(CURL_SPEED_TIME),
            "--speed-limit", str(CURL_SPEED_LIMIT),
            "--no-buffer"]
    if ctx.disable_ssl:
        args.append("-k")
    return args


def _terminate_curl(proc) -> None:
    try:
        proc.terminate()
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            proc.kill()
    except Exception:
        pass


def kill_active_curls(ctx: DownloadCtx) -> None:
    procs = getattr(ctx, 'active_curl_procs', None)
    if not procs:
        return
    for proc in list(procs):
        _terminate_curl(proc)


def iter_curl_chunk(ctx: DownloadCtx, start: int, end: int):
    """curl 子进程流式读取 [start, end] 区间，产出 8KB 数据块。"""
    if not curl_available():
        raise RuntimeError("curl 不可用，无法使用兜底下载")

    args = _build_curl_base(ctx)
    args += _curl_headers_args(ctx.headers, {"Range": f"bytes={start}-{end}"})
    args.append(ctx.url)

    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
    if ctx.active_curl_procs is not None:
        ctx.active_curl_procs.add(proc)
    try:
        yielded = False
        while not ctx.stop_event.is_set():
            block = proc.stdout.read(8192)
            if not block:
                break
            yielded = True
            yield block
        if ctx.stop_event.is_set():
            _terminate_curl(proc)
            return
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            _terminate_curl(proc)
        if proc.returncode and not yielded:
            stderr_text = proc.stderr.read(CURL_STDERR_LIMIT).decode("utf-8", "replace").strip()
            raise RuntimeError(f"curl 退出码 {proc.returncode}: {stderr_text[:200]}")
    finally:
        if ctx.active_curl_procs is not None:
            ctx.active_curl_procs.discard(proc)
        try:
            if proc.poll() is None:
                _terminate_curl(proc)
        except Exception:
            pass
        try:
            proc.stdout.close()
            proc.stderr.close()
        except Exception:
            pass

# --------------------------  --------------------------

try:
    from DownloadUI import update_download_record_by_uuid
except ImportError:

    def update_download_record_by_uuid(uuid, **kwargs):
        pass

def format_speed(speed_bps: float, unit: str = "MB/s") -> str:
    """格式化速度字符串"""
    unit = unit.upper()
    
    if unit == "MB/S":

        if speed_bps < 1000:
            return f"{speed_bps:.2f} B/s"
        elif speed_bps < 1000 ** 2:
            return f"{speed_bps / 1000:.2f} KB/s"
        else:
            return f"{speed_bps / (1000**2):.2f} MB/s"
    
    elif unit == "MIB/S":
       
        if speed_bps < 1024:
            return f"{speed_bps:.2f} B/s"
        elif speed_bps < 1024 ** 2:
            return f"{speed_bps / 1024:.2f} KiB/s"
        else:
            return f"{speed_bps / (1024**2):.2f} MiB/s"
    
    elif unit == "MBPS":
        
        speed_bps = speed_bps * 8  
        if speed_bps < 1000:
            return f"{speed_bps:.2f} bps"
        elif speed_bps < 1000 ** 2:
            return f"{speed_bps / 1000:.2f} Kbps"
        else:
            return f"{speed_bps / (1000**2):.2f} Mbps"
    
    else:
        
        return format_speed(speed_bps, "MB/s")


class DiskSpaceError(OSError):
    pass


DISK_SPACE_MARGIN_MIN = 64 * 1024 * 1024
DISK_SPACE_MARGIN_PCT = 2
DISK_SPACE_CHECK_INTERVAL = 1.0
DISK_SPACE_RATIO_WARN = 200
DISK_SPACE_RATIO_STOP = 100
DISK_SPACE_ITEM_FILE = "文件"


def fmt_disk_size(num: int) -> str:
    size = float(max(0, int(num)))
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if size < 1024 or unit == "TiB":
            return f"{size:.2f}{unit}"
        size /= 1024
    return f"{size:.2f}TiB"
DISK_SPACE_ITEM_BATCH = "批量任务"


def get_disk_free_bytes(path: str) -> int:
    probe = path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    return shutil.disk_usage(probe or os.getcwd()).free


def get_existing_file_size(path: str) -> int:
    try:
        if path and os.path.isfile(path):
            return os.path.getsize(path)
    except Exception:
        pass
    return 0


def check_disk_space(path: str, needed_bytes: int, current_bytes: int = 0) -> Tuple[bool, int, int]:
    free = get_disk_free_bytes(path)
    required = max(0, int(needed_bytes)) - max(0, int(current_bytes))
    margin = max(DISK_SPACE_MARGIN_MIN, int(needed_bytes * DISK_SPACE_MARGIN_PCT / 100))
    return free >= required + margin, free, required


def evaluate_disk_space(path: str, required_bytes: int, free_bytes: Optional[int] = None) -> Dict[str, Any]:
    required = max(0, int(required_bytes))
    if free_bytes is None:
        free_bytes = get_disk_free_bytes(path)
    free = max(0, int(free_bytes))
    ratio = (free / required * 100) if required > 0 else 10000.0
    level = "ok"
    if ratio < DISK_SPACE_RATIO_STOP:
        level = "stop"
    elif ratio < DISK_SPACE_RATIO_WARN:
        level = "warn"
    return {"level": level, "free": free, "required": required,
            "ratio": ratio, "path": path or ""}


def disk_space_needed_bytes(file_total_size: int, downloaded: int = 0) -> int:
    total = max(0, int(file_total_size))
    margin = max(DISK_SPACE_MARGIN_MIN, int(total * DISK_SPACE_MARGIN_PCT / 100))
    return max(0, total - max(0, int(downloaded))) + margin


def format_disk_space_error(free: int, required: int, path: str) -> str:
    margin = max(DISK_SPACE_MARGIN_MIN, int(required * DISK_SPACE_MARGIN_PCT / 100))
    return (
        f"磁盘可用空间不足\n保存目录：{os.path.dirname(path) or path}\n"
        f"还需空间：{required / 1024 / 1024:.2f}MiB（含预留 {margin / 1024 / 1024:.2f}MiB）\n"
        f"可用空间：{free / 1024 / 1024:.2f}MiB\n"
        f"请清理磁盘或更换保存目录后重试。"
    )


def format_disk_space_notice(level: str, free: int, required: int, path: str, item: str = "") -> str:
    free_text = fmt_disk_size(free)
    need_text = fmt_disk_size(required)
    ratio = (free / required * 100) if required > 0 else 10000.0
    if level == "stop":
        head = f"目标位置空间不足：可用空间 {free_text} 小于下载大小 {need_text}"
        tail = "继续可能因空间耗尽而中断，建议清理磁盘或更换保存目录。"
    elif level == "warn":
        head = f"目标位置空间紧张：可用空间 {free_text}，不足下载大小 {need_text} 的 200%"
        tail = "建议预留更多空间，避免下载过程中写满分区。"
    else:
        return ""
    parts = [head]
    if item:
        parts.append(f"检测对象：{item}")
    parts.append(f"保存目录：{os.path.dirname(path) or path}")
    parts.append(f"可用空间占下载大小：{ratio:.0f}%（提示阈值 {DISK_SPACE_RATIO_WARN}%，警告阈值 {DISK_SPACE_RATIO_STOP}%）")
    parts.append(tail)
    return "\n".join(parts)


def is_wx_main_thread() -> bool:
    app = wx.GetApp()
    if app is None:
        return False
    return threading.current_thread() is threading.main_thread()


def _ui_confirm(msg: str, title: str, style: int) -> bool:
    if wx.GetApp() is None:
        print(f"[{title}] {msg}")
        return style & wx.YES_DEFAULT != 0
    return wx.MessageBox(msg, title, style) == wx.YES


def ask_disk_space_ui(level: str, free: int, required: int, path: str, item: str = "") -> bool:
    msg = format_disk_space_notice(level, free, required, path, item)
    if level == "stop":
        return _ui_confirm(msg, "空间不足警告", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING)
    if level == "warn":
        return _ui_confirm(msg, "空间不足提示", wx.YES_NO | wx.YES_DEFAULT | wx.ICON_INFORMATION)
    return True


def confirm_disk_space(ctx: Optional[DownloadCtx], path: str, file_total_size: int,
                       downloaded: int = 0, item: str = "") -> bool:
    required = disk_space_needed_bytes(file_total_size, downloaded)
    info = evaluate_disk_space(path, required)
    level = info["level"]
    if level == "ok":
        return True
    if getattr(ctx, "ui_frame", None) is None or not is_wx_main_thread():
        msg = format_disk_space_notice(level, info["free"], required, path, item)
        if ctx is not None:
            ui_push_log(ctx, msg)
            ui_push_global_status(ctx, "目标位置空间不足，下载已取消" if level == "stop" else "目标位置空间紧张")
        else:
            print(f"[空间不足] {msg}")
        return level != "stop"
    return ask_disk_space_ui(level, info["free"], required, path, item)


def check_batch_disk_space_ui(path: str, sizes: Iterable[int], names: Optional[Iterable[str]] = None) -> bool:
    try:
        from BatchDownload import describe_batch_disk_space, ask_batch_disk_space_ui
    except Exception:
        return True
    summary = describe_batch_disk_space(path, list(sizes), list(names or []))
    if summary.get("level") not in ("warn", "stop"):
        return True
    return ask_batch_disk_space_ui(summary)


def _watch_disk_space(ctx: DownloadCtx) -> None:
    target = os.path.join(ctx.save_path, ctx.filename)
    try:
        ok, free, _ = check_disk_space(target, ctx.file_total_size, ctx.total_downloaded)
    except Exception:
        return
    if ok:
        return
    with ctx.disk_lock:
        if ctx.disk_space_error:
            return
        ctx.disk_space_error = f"磁盘空间不足（可用 {free / 1024 / 1024:.2f}MiB），下载已中止"
        ctx.stop_event.set()
    ui_push_log(ctx, ctx.disk_space_error)
    kill_active_curls(ctx)


def pre_allocate_file(file_path: str, total_size: int, resume: bool = False):
    """纯Python预分配完整占位文件，buffering=0禁用缓冲，fsync强制落盘"""
    if not resume and total_size > 0:
        ok, free, _ = check_disk_space(file_path, total_size, get_existing_file_size(file_path))
        if not ok:
            raise DiskSpaceError(format_disk_space_error(free, total_size, file_path))
    mode = "r+b" if resume else "wb"
    f = open(file_path, mode, buffering=0)
    if not resume and total_size > 0:
        f.seek(total_size - 1)
        try:
            f.write(b"\x00")
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            raise
    return f

def chunk_seek_write(file_obj, offset: int, data: bytes, do_fsync: bool = False) -> bool:
    """文件指定偏移写入。
    
    """
    if not file_obj or len(data) == 0:
        return False
    try:
        file_obj.seek(offset, os.SEEK_SET)
        write_len = file_obj.write(data)
        file_obj.flush()
        if do_fsync:
            os.fsync(file_obj.fileno())
        return write_len == len(data)
    except Exception:
        return False

def flush_single_chunk_buffer(ctx: DownloadCtx, task: ChunkTask, do_fsync: bool = False) -> int:
    """刷新单个分片私有缓冲。
 
    """
    if task.task_buffer is None or task.task_buffer.getbuffer().nbytes == 0:
        return 0
    with task.chunk_lock:
        data = task.task_buffer.getvalue()
        write_offset = task.start_byte + (task.downloaded - len(data))
        retry = 3
        write_ok = False
    
        write_lock = getattr(ctx, "file_write_lock", None)
        while retry > 0 and not write_ok:
            if write_lock is not None:
                with write_lock:
                    write_ok = chunk_seek_write(ctx.file_obj, write_offset, data, do_fsync=do_fsync)
            else:
                write_ok = chunk_seek_write(ctx.file_obj, write_offset, data, do_fsync=do_fsync)
            if not write_ok:
                retry -= 1
                time.sleep(0.05)
        task.task_buffer.seek(0)
        task.task_buffer.truncate()
        return len(data)

def safe_delete_file(filepath: str, max_retry: int = 5) -> bool:
    """安全删除文件，捕获占用异常重试"""
    for i in range(max_retry):
        if not os.path.exists(filepath):
            return True
        try:
            gc.collect()
            os.remove(filepath)
            return True
        except Exception:
            if i < max_retry - 1:
                time.sleep(1)
                continue
            return False
    return False

# -------------------------- 断点续传JSON & NDF导入导出 --------------------------
def dump_progress_json(ctx: DownloadCtx) -> None:

    chunk_list = ctx.chunk_task_list or []
    progress_data = {
        "url": ctx.original_url if ctx.original_url else ctx.url,
 
        "resolved_url": ctx.url or (ctx.original_url if ctx.original_url else ""),
        "save_path": ctx.save_path,
        "filename": ctx.filename,
        "jobs": ctx.jobs,
        "chunk_size": ctx.chunk_size,
        "file_total_size": ctx.file_total_size,
        "total_downloaded": ctx.total_downloaded,
        "chunks": [
            {
                "idx": t.chunk_idx,
                "start": t.start_byte,
                "end": t.end_byte,
                "finished": t.finished,
                "downloaded": t.downloaded
            } for t in chunk_list
        ]
    }
    with open(ctx.ndf_progress_path, "w", encoding="utf-8") as f:
        json.dump(progress_data, f, ensure_ascii=False, indent=2)

def load_progress_json(json_path: str) -> Dict[str, Any]:
    if not os.path.exists(json_path):
        return {}
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)

def export_ndf(ctx: DownloadCtx, export_save_path: str) -> str:
    ndf_full_path = os.path.join(export_save_path, f"{ctx.filename}{NDF_SUFFIX}")
    target_file = os.path.join(ctx.save_path, ctx.filename)
    with zipfile.ZipFile(ndf_full_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        if os.path.exists(target_file):
            zf.write(target_file, arcname=ctx.filename)
        if os.path.exists(ctx.ndf_progress_path):
            zf.write(ctx.ndf_progress_path, arcname=PROGRESS_JSON_NAME)
    return ndf_full_path

def import_ndf(ndf_file_path: str, target_save_dir: str) -> Tuple[bool, Dict[str, Any]]:
    if not ndf_file_path.endswith(NDF_SUFFIX) or not os.path.exists(ndf_file_path):
        return False, {}
    os.makedirs(target_save_dir, exist_ok=True)
    with zipfile.ZipFile(ndf_file_path, "r") as zf:
        zf.extractall(target_save_dir)
    json_path = os.path.join(target_save_dir, PROGRESS_JSON_NAME)
    progress_data = load_progress_json(json_path)
    return True, progress_data

# --------------------------  --------------------------
def split_file_chunks(total_size: int, jobs: int, single_chunk_bytes: int) -> List[ChunkTask]:
    chunk_list = []
    if total_size <= 0:
        return chunk_list
    MIN_CHUNK_BYTE = 64 * 1024
    offset = 0
    idx = 0
    real_chunk_size = max(single_chunk_bytes, MIN_CHUNK_BYTE)

    while offset < total_size:
        end = min(offset + real_chunk_size - 1, total_size - 1)
        chunk_list.append(ChunkTask(
            chunk_idx=idx,
            start_byte=offset,
            end_byte=end,
            chunk_lock=threading.Lock()
        ))
        offset = end + 1
        idx += 1

    if len(chunk_list) < jobs:
        want = min(jobs, max(1, total_size // MIN_CHUNK_BYTE))
        base = total_size // want
        if base > real_chunk_size:
            chunk_list.clear()
            offset = 0
            idx = 0
            while offset < total_size:
                end = min(offset + base - 1, total_size - 1)
                chunk_list.append(ChunkTask(
                    chunk_idx=idx,
                    start_byte=offset,
                    end_byte=end,
                    chunk_lock=threading.Lock()
                ))
                offset = end + 1
                idx += 1
    return chunk_list

# -------------------------- 网络分片--------------------------
def rate_limit_wait(ctx: DownloadCtx, bytes_consumed: int) -> None:
    """全局限速（基于虚拟完成时刻的流控）。
    rate_last_refill 记录上一次已预留的数据块“虚拟完成时间”。每个数据块
    在锁内排队：finish = max(now, 上一次完成时间) + bytes/limit，并把完成时间
    前移；sleep 在锁外执行。这样即使多线程并发，各分片也共享同一张时间表，
    整体下载速度严格不超过 speed_limit_bps。限速为 0 时直接返回不加限制。
    """
    limit = ctx.speed_limit_bps
    if limit <= 0:
        return
    lock = ctx.rate_lock
    if lock is None:
        return
    with lock:
        now = time.time()
        if ctx.rate_last_refill == 0:
            ctx.rate_last_refill = now
            wait_sec = 0.0
        else:
            finish = max(now, ctx.rate_last_refill) + bytes_consumed / limit
            wait_sec = finish - now
            ctx.rate_last_refill = finish
    if wait_sec > 0:
        time.sleep(wait_sec)


def _iter_chunk_via_requests(ctx: DownloadCtx, session, task: ChunkTask,
                             current_offset: int, read_to: int):
    """requests 后端：产出分片数据块。服务器忽略 Range 时抛 RangeUnsupported。"""
    range_header = {"Range": f"bytes={current_offset}-{task.end_byte}"}
    req_headers = {**ctx.headers, **range_header}
    with session.get(ctx.url, headers=req_headers, stream=True,
                     timeout=(CONNECT_TIMEOUT, read_to), verify=(not ctx.disable_ssl)) as resp:
        resp.raise_for_status()
        if resp.status_code == 200 and task.downloaded == 0 and task.start_byte > 0:
            raise RangeUnsupported("服务器忽略 Range 请求（返回 200），不支持多线程分片下载")
        for raw_data in resp.iter_content(chunk_size=8192):
            if not raw_data:
                continue
            yield raw_data


def single_chunk_worker(ctx: DownloadCtx) -> None:
    max_cache_bytes = int(ctx.cache_mb * 1024 * 1024)
    session = requests.Session()
    adapter = requests.adapters.HTTPAdapter(pool_connections=ctx.jobs, pool_maxsize=ctx.jobs)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    retry_times = 0
    while not ctx.stop_event.is_set():
        try:
            task: ChunkTask = ctx.task_queue.get(timeout=1)
        except Exception:
            continue
        if task.finished:
            ctx.task_queue.task_done()
            continue
        if task.task_buffer is None:
            task.task_buffer = BytesIO()
        if task.chunk_lock is None:
            task.chunk_lock = threading.Lock()
        
        total_chunk_len = task.end_byte - task.start_byte + 1
        current_offset = task.start_byte + task.downloaded
        chunk_finish_flag = False
        retry_times = 0
        
        while current_offset <= task.end_byte and not ctx.stop_event.is_set():
            if retry_times >= DEFAULT_RETRY:
                with ctx.global_lock:
                    task.failed = True
                ui_push_log(ctx, f"分片{task.chunk_idx}重试次数耗尽({DEFAULT_RETRY})，放弃下载")
                break
            offset_before = current_offset
            try:
                read_to = max(5, min(int(DEFAULT_TIMEOUT), int(getattr(ctx, 'read_stall_timeout', READ_STALL_TIMEOUT))))
                if ctx.use_curl:
                    source = iter_curl_chunk(ctx, current_offset, task.end_byte)
                else:
                    source = _iter_chunk_via_requests(ctx, session, task, current_offset, read_to)
                last_data_ts = time.time()
                got_data = False
                for raw_data in source:
                    if ctx.stop_event.is_set():
                        flush_single_chunk_buffer(ctx, task, do_fsync=True)
                        break
                    if not raw_data:
                        continue
                    got_data = True
                    last_data_ts = time.time()
                    data_len = len(raw_data)
                    # 全局限速：限制整体下载速度（0 时不生效）
                    rate_limit_wait(ctx, data_len)
                    task.task_buffer.write(raw_data)
                    with task.chunk_lock:
                        task.downloaded += data_len

                    with ctx.global_lock:
                        ctx.total_downloaded += data_len
                    
                    if task.task_buffer.getbuffer().nbytes >= max_cache_bytes:
                        flush_single_chunk_buffer(ctx, task)
                    
                    pct = min(int((task.downloaded / total_chunk_len) * 100), 100)
                    ui_push_chunk_progress(ctx, task.chunk_idx, task.downloaded, total_chunk_len)
                    current_offset = task.start_byte + task.downloaded
                    if task.downloaded >= total_chunk_len:
                        chunk_finish_flag = True
                        break
                    # 停滞看门狗
                    if not ctx.stop_event.is_set() and (time.time() - last_data_ts) > read_to:
                        raise requests.exceptions.ReadTimeout("读取停滞超时，主动重试")
                if not got_data:
                    raise requests.exceptions.ReadTimeout("服务器未返回任何数据，主动重试")
            
            
            except RangeUnsupported as e:
                with ctx.global_lock:
                    task.failed = True
                ui_push_log(ctx, f"分片{task.chunk_idx}失败: {str(e)}")
                ui_push_global_status(ctx, "下载失败：服务器不支持分片下载")
                break
            except Exception as e:
                retry_times += 1
                err_msg = f"分片{task.chunk_idx}异常 重试{retry_times}/{DEFAULT_RETRY}: {str(e)}"
                print(f"分片{task.chunk_idx}异常 重试{retry_times}/{DEFAULT_RETRY}: {str(e)}")
                ui_push_log(ctx, err_msg)
                time.sleep(2)
            
            else:
   
                if not chunk_finish_flag and current_offset <= offset_before:
                    retry_times += 1
                    ui_push_log(ctx, f"分片{task.chunk_idx}本轮无数据推进 重试{retry_times}/{DEFAULT_RETRY}")
                    time.sleep(1)
        
        
        flush_single_chunk_buffer(ctx, task, do_fsync=True)
        
        if task.downloaded >= total_chunk_len:
            with ctx.global_lock:
                task.finished = True
            ui_push_log(ctx, f"分片{task.chunk_idx}数据下载完成")

        
        ctx.task_queue.task_done()
    
    session.close()

# -------------------------- UI异步推送--------------------------
def ui_push_global_status(ctx: DownloadCtx, msg: str) -> None:
    if ctx.stop_event.is_set() or ctx.ui_frame is None:
        return
    wx.CallAfter(ctx.ui_frame.set_status_text, msg)

def ui_push_log(ctx: DownloadCtx, msg: str) -> None:
    if ctx.stop_event.is_set() or ctx.ui_frame is None:
        return
    wx.CallAfter(ctx.ui_frame.append_log, msg)

def ui_push_chunk_progress(ctx: DownloadCtx, chunk_idx: int, downloaded: int, chunk_total: int) -> None:
    if ctx.stop_event.is_set() or ctx.ui_frame is None:
        return
    pct = min(int((downloaded / chunk_total) * 100), 100)
    wx.CallAfter(ctx.ui_frame.update_grid_cell, chunk_idx, pct)
def ui_refresh_speed_panel(ctx: DownloadCtx) -> None:

    if ctx.stop_event.is_set() or ctx.ui_frame is None or ctx.file_total_size == 0:
        return
    
    now_ts = time.time()
    delta_ts = now_ts - ctx.last_speed_calc_ts
    

    if delta_ts < 0.3:  
        return
    
    with ctx.global_lock:
        delta_bytes = ctx.total_downloaded - ctx.last_total_bytes
        ctx.last_total_bytes = ctx.total_downloaded
        ctx.last_speed_calc_ts = now_ts
    

    current_speed = delta_bytes / delta_ts if delta_ts > 0 else 0

    if not hasattr(ctx, 'last_avg_speed') or ctx.last_avg_speed is None:
        ctx.last_avg_speed = current_speed
    else:
        ctx.last_avg_speed = 0.7 * current_speed + 0.3 * ctx.last_avg_speed
    

    avg_speed = ctx.last_avg_speed
    if avg_speed > 0 and avg_speed < 1.0:
        avg_speed = 0.0

    speed_str = format_speed(avg_speed, ctx.speed_unit)
    
 
    elapsed_sec = now_ts - ctx.start_ts
    h, rem = divmod(elapsed_sec, 3600)
    m, s = divmod(rem, 60)
    time_str = f"{int(h):02d}:{int(m):02d}:{int(s):02d}"
    
  
    if avg_speed > 0:
        remain_bytes = ctx.file_total_size - ctx.total_downloaded
        remain_sec_raw = remain_bytes / avg_speed
        remain_sec_raw = max(0, remain_sec_raw)
        
        if not hasattr(ctx, 'last_remain_sec') or ctx.last_remain_sec is None:
            ctx.last_remain_sec = remain_sec_raw
        else:

            ctx.last_remain_sec = 0.5 * remain_sec_raw + 0.5 * ctx.last_remain_sec
        
        remain_sec = ctx.last_remain_sec
        
        rh, rrem = divmod(remain_sec, 3600)
        rm, rs = divmod(rrem, 60)
        remain_str = f"{int(rh):02d}:{int(rm):02d}:{int(rs):02d}"
    else:
        remain_str = "计算中"
    
    global_pct = min(int((ctx.total_downloaded / ctx.file_total_size) * 100), 100)
    
    wx.CallAfter(ctx.ui_frame.refresh_speed_info, speed_str, time_str, remain_str, global_pct)
# -------------------------- 顶层调度核心函数 --------------------------

def schedule_download_task(ctx: DownloadCtx) -> None:
    ctx.start_ts = time.time()
    ctx.last_speed_calc_ts = ctx.start_ts
    ctx.task_queue = Queue(maxsize=len(ctx.chunk_task_list))
    
    if ctx.file_total_size <= 0:
        ui_push_global_status(ctx, "错误：未获取到文件总大小，无法分片下载")
        ui_push_log(ctx, "服务器未返回content-length，不支持多线程下载")
        _ui_fail_warning(ctx, "未获取到文件总大小（服务器未返回 content-length），不支持多线程下载。")
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, 0, ctx.uuid)
        return
    
    for task in ctx.chunk_task_list:
        ctx.task_queue.put(task)
    
    target_full_path = os.path.join(ctx.save_path, ctx.filename)
    has_resume_data = sum(t.downloaded for t in ctx.chunk_task_list) > 0
    
    if not confirm_disk_space(ctx, target_full_path, ctx.file_total_size,
                              0, f"{DISK_SPACE_ITEM_FILE} {ctx.filename}"):
        ok, free, required = check_disk_space(target_full_path, ctx.file_total_size, 0)
        ctx.disk_space_error = format_disk_space_error(free, required, target_full_path)
        ui_push_global_status(ctx, "目标位置空间不足，下载已取消")
        if ctx.uuid:
            update_download_record_by_uuid(ctx.uuid, status="失败：磁盘空间不足", file_size=0)
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, 0, ctx.uuid)
        return
    if not has_resume_data:
        ctx.last_disk_check_ts = time.time()
    
    try:
        ctx.file_obj = pre_allocate_file(target_full_path, ctx.file_total_size, resume=has_resume_data)
    except Exception as e:
        ui_push_global_status(ctx, f"文件创建失败: {str(e)}")
        ui_push_log(ctx, f"目标路径：{target_full_path}")
        _ui_fail_warning(ctx, f"文件创建失败，无法开始下载。\n目标路径：{target_full_path}\n错误：{str(e)}")
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, 0, ctx.uuid)
        return
    
    ui_push_global_status(ctx, f"{ctx.file_total_size / 1024 / 1024:.2f}MiB")
    

    worker_threads = []
    for _ in range(ctx.jobs):
        t = threading.Thread(target=single_chunk_worker, args=(ctx,), daemon=True)
        worker_threads.append(t)
        t.start()
    

    stall_limit = GLOBAL_STALL_TIMEOUT
    last_progress_bytes = ctx.total_downloaded
    last_progress_ts = time.time()

    while not ctx.stop_event.is_set():
        if any(t.failed for t in ctx.chunk_task_list):
            ui_push_global_status(ctx, f"下载失败：{sum(1 for t in ctx.chunk_task_list if t.failed)} 个分片重试耗尽")
            break
        all_chunk_finished = all(t.finished for t in ctx.chunk_task_list)
        if all_chunk_finished:
            break
        with ctx.global_lock:
            cur_progress_bytes = ctx.total_downloaded
        if cur_progress_bytes > last_progress_bytes:
            last_progress_bytes = cur_progress_bytes
            last_progress_ts = time.time()
        elif time.time() - last_progress_ts > stall_limit:
            ui_push_global_status(ctx, f"下载失败：{int(stall_limit)} 秒无任何数据推进，已终止")
            ui_push_log(ctx, f"全局停滞保护触发：{int(stall_limit)} 秒内无字节下载，主动终止（链接可能被限速/防盗链/服务器无响应）")
            break
        ui_refresh_speed_panel(ctx)
        now_ts = time.time()
        if now_ts - ctx.last_disk_check_ts >= DISK_SPACE_CHECK_INTERVAL:
            ctx.last_disk_check_ts = now_ts
            _watch_disk_space(ctx)
        time.sleep(0.1)
    

    ctx.stop_event.set()
    kill_active_curls(ctx)
    

    if ctx.file_obj is not None:
        ctx.file_obj.flush()
        os.fsync(ctx.file_obj.fileno())
        ctx.file_obj.close()
        ctx.file_obj = None

   
    if not all(t.finished for t in ctx.chunk_task_list):
        try:
            dump_progress_json(ctx)
        except Exception as e:
            ui_push_log(ctx, f"保存断点进度失败: {str(e)}")

    try:
        import Shutdown as _SD
        _shutting_down = _SD.is_started()
    except Exception:
        _shutting_down = False

    def background_cleanup():
        try:
            ctx.task_queue.join()
            for t in worker_threads:
                if t.is_alive():
                    t.join(timeout=2)
         
        except Exception as e:
            ui_push_log(ctx, f"后台清理失败: {str(e)}")
    
    threading.Thread(target=background_cleanup, daemon=True).start()
    
  
    if _shutting_down:
        unregister_context(ctx)
        return

    if ctx.pause_requested and not all(t.finished for t in ctx.chunk_task_list):
        try:
            dump_progress_json(ctx)
        except Exception as e:
            ui_push_log(ctx, f"保存断点进度失败: {str(e)}")
        if ctx.ui_frame is not None:
            wx.CallAfter(ctx.ui_frame.on_paused)
        return


    final_file_size = os.path.getsize(target_full_path) if os.path.exists(target_full_path) else 0
    all_chunk_finished = all(t.finished for t in ctx.chunk_task_list)
    file_complete = (final_file_size == ctx.file_total_size)
    binary_valid = True
    
    if file_complete and final_file_size > 0:
        try:
            with open(target_full_path, "rb") as f:
                check_size = min(1024, final_file_size)
                head = f.read(check_size)
                
                if final_file_size > check_size:
                    f.seek(-check_size, os.SEEK_END)
                    tail = f.read(check_size)
                    if all(b == 0 for b in head) and all(b == 0 for b in tail):
                        binary_valid = False
                else:
                    if all(b == 0 for b in head):
                        binary_valid = False
        except Exception as e:
            ui_push_log(ctx, f"文件校验警告: {str(e)}")
    
    time_cost_sec = time.time() - ctx.start_ts
    h, rem = divmod(time_cost_sec, 3600)
    m, s = divmod(rem, 60)
    time_str = f"{int(h):02d}:{int(m):02d}:{int(s):02d}"
    
  
    if all_chunk_finished and file_complete and binary_valid:
        ui_push_global_status(ctx, "全部分片下载完成，磁盘文件校验通过")
        ui_push_log(ctx, f"下载完成，文件完整，大小：{final_file_size}字节")
        
        if ctx.run_after == "Open":
            try:
                os.startfile(target_full_path)
            except:
                pass
        elif ctx.run_after == "Shutdown":
            ui_push_log(ctx, "10秒后执行关机，可关闭窗口取消")
            time.sleep(10)
            os.system("shutdown /s /t 0")
        
        if ctx.uuid:
            update_download_record_by_uuid(ctx.uuid, status="已完成", file_size=final_file_size)
        
        download_result = {
            'success': True,
            'file_size': final_file_size,
            'save_path': ctx.save_path,
            'filename': ctx.filename,
            'time_cost': time_str,
            'threads': ctx.jobs
        }

        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, True, final_file_size, ctx.uuid)
        
        avg_speed = final_file_size / time_cost_sec if time_cost_sec > 0 else 0
        
        ctx.download_completed = True

        # 下载成功
        if ctx.ndf_progress_path and os.path.exists(ctx.ndf_progress_path):
            try:
                os.remove(ctx.ndf_progress_path)
            except Exception:
                pass

        # 清理下载目录
        try:
            import DownloadCleanup
            DownloadCleanup.cleanup_download_artifacts(ctx.save_path, ctx.filename)
            DownloadCleanup.cleanup_stale_progress_files()
        except Exception:
            pass

        def show_complete_dialog_and_close():
            if ctx._completion_handled:
                return
            from CompleteReport import show_download_complete_report
            _notify_download_done(ctx, target_full_path, final_file_size)
            show_download_complete_report(
                parent=ctx.ui_frame,
                filename=ctx.filename,
                save_path=ctx.save_path,
                file_size=final_file_size,
                time_cost=time_str,
                average_speed=avg_speed,
                speed_unit=ctx.speed_unit 
            )
            if ctx.ui_frame and not ctx._completion_handled:
                ctx.ui_frame._handle_completed_close()
        
        wx.CallAfter(show_complete_dialog_and_close)
    
    # 下载失败
    elif ctx.disk_space_error and not all_chunk_finished:
        ui_push_global_status(ctx, "磁盘空间不足，下载已中止")
        ui_push_log(ctx, f"内存统计总字节:{ctx.total_downloaded}，磁盘真实大小:{final_file_size}，原始文件大小:{ctx.file_total_size}")
        _ui_fail_warning(ctx, f"{ctx.disk_space_error}\n断点进度已保存，清理磁盘后可在下载管理器中恢复下载。")
        if ctx.uuid:
            update_download_record_by_uuid(ctx.uuid, status="失败：磁盘空间不足", file_size=final_file_size)
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, final_file_size, ctx.uuid)
    elif any(t.failed for t in ctx.chunk_task_list):
        failed_cnt = sum(1 for t in ctx.chunk_task_list if t.failed)
        ui_push_global_status(ctx, f"下载失败：{failed_cnt} 个分片重试耗尽")
        ui_push_log(ctx, f"内存统计总字节:{ctx.total_downloaded}，磁盘真实大小:{final_file_size}，原始文件大小:{ctx.file_total_size}")
        _ui_fail_warning(ctx, f"下载失败：{failed_cnt} 个分片重试耗尽，无法完成下载。\n可稍后在下载管理器中点击未完成项目恢复下载。")
        if ctx.uuid:
            update_download_record_by_uuid(ctx.uuid, status="失败：分片重试耗尽", file_size=final_file_size)
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, final_file_size, ctx.uuid)
    elif not all_chunk_finished:
        if not file_complete or not binary_valid:
            ui_push_global_status(ctx, "警告：分片显示完成，但磁盘文件数据缺失/损坏！")
            ui_push_log(ctx, f"内存统计总字节:{ctx.total_downloaded}，磁盘真实大小:{final_file_size}，原始文件大小:{ctx.file_total_size}")
            wx.CallAfter(wx.MessageBox, "文件分片显示完成，但磁盘文件存在空洞/数据损坏，请重新下载！", "文件校验失败", wx.ICON_ERROR)
        else:
            ui_push_global_status(ctx, "下载中断，存在未完成分片，支持续传")
            ui_push_log(ctx, f"已保存断点文件：{ctx.ndf_progress_path}")
            _ui_fail_warning(ctx, f"下载中断，存在未完成分片。\n可通过下载管理器点击该未完成项目恢复下载。", "下载中断", wx.OK | wx.ICON_WARNING)
        
        if ctx.uuid:
            update_download_record_by_uuid(ctx.uuid, status="失败：下载中断", file_size=final_file_size)
        if ctx.completion_callback:
            wx.CallAfter(ctx.completion_callback, False, final_file_size, ctx.uuid)
    
    ui_push_global_status(ctx, "调度线程退出")
    unregister_context(ctx)

# -------------------------- 初始化下载上下文 --------------------------
def init_download_context(
    url: str,
    save_path: str,
    filename: str,
    jobs: int,
    chunk_size: int,
    headers: dict,
    cache_mb: float,
    run_after: str = None,
    disable_ssl: bool = False,
    completion_callback = None,
    resume_json_path: str = "",
    uuid: str = "",
    speed_unit: str = "MB/s"
) -> DownloadCtx:
    ctx = DownloadCtx(
        url=url,
        save_path=save_path,
        filename=filename,
        jobs=jobs,
        chunk_size=chunk_size,
        headers=headers if headers else {},
        cache_mb=cache_mb,
        run_after=run_after,
        disable_ssl=disable_ssl,
        completion_callback=completion_callback,
        uuid=uuid, 
        speed_unit=speed_unit,
        stop_event=threading.Event(),
        global_lock=threading.Lock(),
        file_write_lock=threading.Lock()
    )
   
    ctx.original_url = url or ""
    
    ctx.read_stall_timeout = READ_STALL_TIMEOUT
 
    ctx.ndf_progress_path = os.path.join(get_download_process_dir(), f"{filename}_{PROGRESS_JSON_NAME}")
    ctx._resume_json_path = resume_json_path
    ctx.last_speed_calc_ts = 0.0
    ctx.last_total_bytes = 0
    ctx.total_downloaded = 0
    ctx.file_obj = None
    ctx.info_error = ""
    ctx.pause_requested = False
    
    ctx.speed_limit_bps = 0.0
    ctx.rate_lock = threading.Lock()
    ctx.rate_last_refill = 0.0
    ctx.use_curl = False
    ctx.active_curl_procs = set()
    ctx.disk_space_error = ""
    ctx.disk_space_warning = ""
    ctx.disk_lock = threading.Lock()
    ctx.last_disk_check_ts = 0.0
    register_context(ctx)
    return ctx

def _probe_with_requests(url: str, headers: Dict[str, str], disable_ssl: bool,
                         result_box: Dict[str, Any], done_event: threading.Event) -> None:
    """后台线程：用 requests 探测状态码 / 最终 URL / 大小。"""
    session = None
    try:
        session = requests.Session()
        session.max_redirects = 16
        with session.get(url, headers=headers, stream=True,
                         timeout=(CONNECT_TIMEOUT, DEFAULT_TIMEOUT), verify=not disable_ssl) as r:
            result_box["status"] = r.status_code
            result_box["final_url"] = (r.url or "").strip()
            result_box["size"] = int(r.headers.get("content-length", 0) or 0)
            if r.status_code < 400 and result_box["size"] <= 0:
                head_resp = requests.head(
                    r.url or url, headers=headers, timeout=(CONNECT_TIMEOUT, DEFAULT_TIMEOUT),
                    verify=not disable_ssl, allow_redirects=True)
                try:
                    if head_resp.status_code < 400:
                        result_box["final_url"] = (head_resp.url or "").strip() or result_box["final_url"]
                        result_box["size"] = int(head_resp.headers.get("content-length", 0) or 0)
                finally:
                    head_resp.close()
    except Exception as e:
        result_box["error"] = str(e) or type(e).__name__
    finally:
        result_box["done"] = True
        done_event.set()
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def _probe_source(ctx: DownloadCtx) -> Dict[str, Any]:
    """双路探测 requests 与 curl，识别 TLS 指纹封锁。"""
    outcome = {"ok": False, "status": 0, "final_url": "", "size": 0,
               "error": "", "use_curl": False}

    req_box: Dict[str, Any] = {"status": 0, "final_url": "", "size": 0, "error": "", "done": False}
    req_done = threading.Event()
    req_thread = threading.Thread(
        target=_probe_with_requests,
        args=(ctx.url, ctx.headers, ctx.disable_ssl, req_box, req_done),
        daemon=True)
    req_thread.start()

    req_finished_in_time = req_done.wait(CURL_PROBE_TIMEOUT)

    use_curl = False
    curl_res: Dict[str, Any] = {}
    if curl_available():
        if not req_finished_in_time:
            curl_res = curl_probe(ctx.url, ctx.headers, ctx.disable_ssl, CURL_PROBE_TIMEOUT)
            if curl_res.get("ok"):
                use_curl = True
                ui_push_log(ctx, f"requests 探测超过 {CURL_PROBE_TIMEOUT}s 未响应而 curl 正常，切换 curl 后端（疑似 TLS 指纹封锁）")
        else:
            req_ok = (req_box.get("status") or 0) < 400 and not req_box.get("error")
            if not req_ok:
                curl_res = curl_probe(ctx.url, ctx.headers, ctx.disable_ssl, CURL_PROBE_TIMEOUT)
                if curl_res.get("ok"):
                    use_curl = True
                    ui_push_log(ctx, "requests 探测失败但 curl 成功，切换 curl 后端")
    elif not req_finished_in_time:
        ui_push_log(ctx, "未找到 curl 可执行文件，无法启用兜底后端；该链接可能因 TLS 指纹封锁而长时间无响应")

    if not req_finished_in_time and not use_curl:
        # 8s 只是“启动 curl 对照”的阈值，不是放弃时限；
        # 慢但最终会响应的服务器仍需按 DEFAULT_TIMEOUT 继续等待（与旧版行为一致）。
        req_done.wait(DEFAULT_TIMEOUT)

    if use_curl:
        outcome["ok"] = True
        outcome["status"] = curl_res.get("status", 0)
        outcome["final_url"] = curl_res.get("final_url", "")
        outcome["size"] = curl_res.get("total_size", 0)
        outcome["use_curl"] = True
        return outcome

    if curl_res:
        outcome["curl_status"] = int(curl_res.get("status") or 0)
        outcome["curl_tried"] = True

    if req_box.get("done") and not req_box.get("error"):
        status = req_box.get("status") or 0
        if status >= 400:
            outcome["status"] = status
            outcome["error"] = f"服务器返回 HTTP {status}，链接可能已失效或需要 Cookie/请求头（拒绝鉴权）"
            return outcome
        outcome["ok"] = True
        outcome["status"] = status
        outcome["final_url"] = req_box.get("final_url", "")
        outcome["size"] = req_box.get("size", 0)
        return outcome

    outcome["error"] = req_box.get("error") or "获取文件信息超时"
    return outcome


def probe_source_with_retry(ctx: DownloadCtx) -> Dict[str, Any]:
    """对 403/429/503 这类可能临时的风控响应做有限重试（间隔递增退避）。"""
    result: Dict[str, Any] = {}
    for attempt in range(1, PROBE_RETRY_TIMES + 1):
        result = _probe_source(ctx)
        if result.get("ok"):
            return result
        if result.get("status") not in PROBE_RETRY_STATUS:
            return result
        if attempt < PROBE_RETRY_TIMES and not ctx.stop_event.is_set():
            wait_sec = PROBE_RETRY_DELAY * attempt
            hint = ""
            if result.get("curl_tried") and (result.get("curl_status") or 0) >= 400:
                hint = "（requests 与 curl 均被拒，疑似站点风控限流，请稍后再试）"
            ui_push_log(ctx, f"探测返回 HTTP {result.get('status')}{hint}，{wait_sec}s 后重试（{attempt}/{PROBE_RETRY_TIMES}）")
            time.sleep(wait_sec)
    return result


def fetch_file_size_and_setup_chunks(ctx: DownloadCtx):
    resume_data = {}
    if ctx._resume_json_path and os.path.exists(ctx._resume_json_path):
        resume_data = load_progress_json(ctx._resume_json_path)
    ctx.original_url = ctx.url or ""
    ctx.info_error = ""
    probe = probe_source_with_retry(ctx)
    if probe.get("ok"):
        final_url = (probe.get("final_url") or "").strip()
        if final_url and final_url != ctx.url:
            ui_push_log(ctx, f"已重定向到: {final_url}")
            ctx.url = final_url
        ctx.use_curl = bool(probe.get("use_curl"))
        ctx.file_total_size = int(probe.get("size") or 0)
        if ctx.use_curl:
            ui_push_log(ctx, f"使用 curl 后端，文件大小 {ctx.file_total_size} 字节")
        if ctx.file_total_size <= 0:
            ctx.info_error = "服务器未返回 content-length，无法获得文件大小"
            ui_push_log(ctx, ctx.info_error)
    else:
        ctx.info_error = probe.get("error") or "获取文件信息失败"
        if probe.get("curl_tried") and (probe.get("curl_status") or 0) >= 400:
            ctx.info_error += "（requests 与 curl 均被拒绝，疑似站点风控/限流，请稍后重试或检查 Cookie）"
        ui_push_log(ctx, f"获取文件大小异常: {ctx.info_error}")
        ctx.file_total_size = resume_data.get("file_total_size", 0)
    if resume_data and "chunks" in resume_data:
        ctx.chunk_task_list = [
            ChunkTask(
                chunk_idx=c["idx"],
                start_byte=c["start"],
                end_byte=c["end"],
                finished=c["finished"],
                downloaded=c["downloaded"],
                chunk_lock=threading.Lock()
            ) for c in resume_data["chunks"]
        ]
    else:
        ctx.chunk_task_list = split_file_chunks(ctx.file_total_size, ctx.jobs, ctx.chunk_size)
    ctx.total_downloaded = sum(t.downloaded for t in ctx.chunk_task_list)
    if ctx.file_total_size > 0 and getattr(ctx, "ui_frame", None) is None:
        item = f"{DISK_SPACE_ITEM_FILE} {ctx.filename}"
        if not confirm_disk_space(ctx, os.path.join(ctx.save_path, ctx.filename),
                                  ctx.file_total_size, ctx.total_downloaded, item):
            ctx.stop_event.set()
            return
        info = evaluate_disk_space(os.path.join(ctx.save_path, ctx.filename),
                                   disk_space_needed_bytes(ctx.file_total_size, ctx.total_downloaded))
        if info["level"] == "warn":
            ctx.disk_space_warning = format_disk_space_notice(
                "warn", info["free"], info["required"],
                os.path.join(ctx.save_path, ctx.filename), item)

# -------------------------- 下载完成弹窗UI --------------------------
def _open_local_file(path):
    try:
        if platform.system() == "Windows":
            os.startfile(path)
        else:
            subprocess.Popen(["xdg-open", path])
    except Exception as e:
        logging.warning(f"打开文件失败: {e}")


def _notify_download_done(ctx, file_path, file_size):
    try:
        from Notifier import Notification
        size_mb = file_size / 1024 / 1024
        Notification(
            app_id="Nodanium",
            title="下载完成",
            msg=f"{ctx.filename}\n{size_mb:.2f} MB",
            duration="long",
            file_path=file_path,
            on_click=lambda p=file_path: _open_local_file(p),
        ).show_async()
    except Exception as e:
        logging.warning(f"下载完成通知失败: {e}")


class DownloadCompleteDialog(wx.Dialog):
    def __init__(self, ctx: DownloadCtx):
        super().__init__(None, title=f"下载 - {ctx.filename}", size=(500, 400))
        
        self.SetDoubleBuffered(True)
        
        self.ctx = ctx
        self.ctx.ui_frame = self
        self.grid_cell_pct: List[int] = [
            100 if t.finished else min(100, int(t.downloaded / max(1, t.end_byte - t.start_byte + 1) * 100))
            for t in ctx.chunk_task_list
        ]
        self.panel = wx.Panel(self)
        self.panel.SetDoubleBuffered(True)
        self.offscreen_bmp: Optional[wx.Bitmap] = None
        self.grid_col_count = 1
        self.cell_w = GRID_CELL_SIZE
        self.cell_h = GRID_CELL_SIZE
        self.grid_w = 0
        self.grid_h = 0
        self.updating_grid = False
        self.refresh_pending = False
        self.last_refresh_time = 0
        self.is_painting = False
        self.is_layouting = False 
        self.is_refreshing = False  
        
    
        self.Bind(wx.EVT_SIZE, self.on_window_size)
        
        self.create_ui_layout()
        self.Bind(wx.EVT_CLOSE, self.on_window_close)
        self.start_schedule_thread()
        self.Centre()
        self.Show()

    def shutdown_targets(self):
        return []

# -------------------------- 下载主窗口UI（无业务逻辑，仅渲染） --------------------------

class DownloadFrame(wx.Frame):
    def __init__(self, ctx: DownloadCtx):
        super().__init__(None, title=f"下载 - {ctx.filename}", size=(500, 400))
        

        self.SetDoubleBuffered(True)
        
        self.ctx = ctx
        self.ctx.ui_frame = self
        self.cell_w = GRID_CELL_SIZE
        self.cell_h = GRID_CELL_SIZE
        
        self.grid_cell_pct: List[int] = []
        if ctx.chunk_task_list:
            self.grid_cell_pct = [
                100 if t.finished else min(100, int(t.downloaded / max(1, t.end_byte - t.start_byte + 1) * 100))
                for t in ctx.chunk_task_list
            ]
        
        self.panel = wx.Panel(self)
        self.panel.SetDoubleBuffered(True)
        self.is_initializing = True
        self.Bind(wx.EVT_SIZE, self.on_window_size)
        
        self.create_ui_layout()
        self.Bind(wx.EVT_CLOSE, self.on_window_close)
        self.Centre()
        self.Show()
    
    def setup_grid_and_start(self):
        if not self.ctx.chunk_task_list:
            reason = self.ctx.info_error or ""
            msg = "未获取到文件信息"
            if reason:
                msg += f"\n原因：{reason}"
            wx.CallAfter(self._on_init_failed, msg)
            return
        self.is_initializing = False
        self.grid_cell_pct = [
            100 if t.finished else min(100, int(t.downloaded / max(1, t.end_byte - t.start_byte + 1) * 100))
            for t in self.ctx.chunk_task_list
        ]
        self._update_grid_after_init()
        self.set_status_text(f"文件大小: {self.ctx.file_total_size / 1024 / 1024:.2f}MiB")
        wx.CallAfter(self._start_download)
    
    def _update_grid_after_init(self):
        if self.grid_cell_pct:
            total_cols = max(1, 400 // self.cell_w)
            total_rows = (len(self.grid_cell_pct) + total_cols - 1) // total_cols
            init_grid_w = max(total_cols * self.cell_w, 1)
            init_grid_h = max(total_rows * self.cell_h, 1)
            self.grid_scroll.SetVirtualSize((init_grid_w, init_grid_h))
            self.grid_panel.SetMinSize((init_grid_w, init_grid_h))
            self.grid_scroll.Layout()
        self.panel.Layout()
        self.grid_panel.Refresh()
    
    def _start_download(self):
        self.start_schedule_thread()
    
    def _on_init_failed(self, msg: str):
        self.set_status_text(msg)
        self.add_log(msg)
        self.btn_pause.Enable(False)
        self.btn_export.Enable(False)
        # 获取文件信息失败时主动弹窗告知用户，避免窗口停留在“正在获取文件信息”而静默无提示
        _safe_message(
            f"{msg}\n\n无法完成下载，请检查链接是否有效或网络是否正常，稍后重试。",
            "获取文件信息失败",
            wx.OK | wx.ICON_ERROR,
        )
    
    @staticmethod
    def _fmt_size(num: float) -> str:
        """将字节数格式化为可读字符串"""
        if num < 0:
            return "--"
        if num < 1024:
            return f"{num:.0f} B"
        elif num < 1024 * 1024:
            return f"{num / 1024:.1f} KB"
        elif num < 1024 * 1024 * 1024:
            return f"{num / (1024 * 1024):.2f} MB"
        else:
            return f"{num / (1024 * 1024 * 1024):.2f} GB"

    def create_ui_layout(self):
        main_vbox = wx.BoxSizer(wx.VERTICAL)
        
        # -------------------------- 顶部：总进度条 + 状态 --------------------------
        top_box = wx.BoxSizer(wx.HORIZONTAL)
        self.global_gauge = wx.Gauge(self.panel, range=100, size=(-1, 22))
        top_box.Add(self.global_gauge, proportion=1, flag=wx.EXPAND | wx.RIGHT, border=10)
        self.status_label = wx.StaticText(self.panel, label="正在获取文件信息...")
        top_box.Add(self.status_label, proportion=0)
        main_vbox.Add(top_box, flag=wx.EXPAND | wx.ALL, border=6)



        # -------------------------- 实时速度栏 --------------------------
        speed_box = wx.BoxSizer(wx.HORIZONTAL)
        self.speed_text = wx.StaticText(self.panel, label="总速度: 0 B/s")
        self.speed_text.SetMinSize((130, -1))
        self.elapsed_text = wx.StaticText(self.panel, label="已耗时: 00:00:00")
        self.remain_text = wx.StaticText(self.panel, label="预计剩余: --")
        speed_box.Add(self.speed_text, flag=wx.RIGHT, border=15)
        speed_box.Add(self.elapsed_text, flag=wx.RIGHT, border=15)
        speed_box.Add(self.remain_text)
        main_vbox.Add(speed_box, flag=wx.LEFT | wx.TOP | wx.BOTTOM, border=4)

        # -------------------------- 信息面板 --------------------------
        
        self.info_pane = wx.CollapsiblePane(self.panel, label="详细信息", style=wx.CP_DEFAULT_STYLE)
        info_panel = self.info_pane.GetPane()
        info_sizer = wx.BoxSizer(wx.VERTICAL)
        info_grid = wx.GridSizer(cols=2, vgap=2, hgap=12)
        self._info_labels = {}
    
        info_defs = [
            ("percent", "下载进度", "0%"),
            ("threads", "并发线程数", "--"),
            ("size", "已下载大小", "0 B"),
            ("total", "文件总大小", "--"),
            ("chunk", "分片(已完成/总数)", "--"),
            ("remaining", "剩余大小", "--"),
            ("disk_free", "磁盘可用", "--"),
        ]
        for key, label, init in info_defs:
            name_txt = wx.StaticText(info_panel, label=f"{label}:")
            name_txt.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
            val_txt = wx.StaticText(info_panel, label=init)
            val_txt.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
            info_grid.Add(name_txt, 0, wx.ALIGN_LEFT | wx.ALIGN_CENTER_VERTICAL)
            info_grid.Add(val_txt, 0, wx.ALIGN_LEFT | wx.ALIGN_CENTER_VERTICAL)
            self._info_labels[key] = val_txt
        info_sizer.Add(info_grid, 0, wx.EXPAND | wx.ALL, 4)
        
        for key, label, init in (("save_path", "保存目录", "--"), ("filename", "文件名", "--")):
            row = wx.BoxSizer(wx.HORIZONTAL)
            name_txt = wx.StaticText(info_panel, label=f"{label}:")
            name_txt.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
            val_txt = wx.StaticText(info_panel, label=init)
            val_txt.SetFont(wx.Font(9, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
            row.Add(name_txt, 0, wx.ALIGN_LEFT | wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 6)
            row.Add(val_txt, 1, wx.ALIGN_LEFT | wx.ALIGN_CENTER_VERTICAL)
            info_sizer.Add(row, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 4)
            self._info_labels[key] = val_txt
        info_panel.SetSizer(info_sizer)
        main_vbox.Add(self.info_pane, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=5)
        self.info_pane.Collapse()

        # -------------------------- 限速面板（折叠） --------------------------
        self.limit_pane = wx.CollapsiblePane(self.panel, label="限速设置", style=wx.CP_DEFAULT_STYLE)
        limit_panel = self.limit_pane.GetPane()
        limit_sizer = wx.BoxSizer(wx.HORIZONTAL)
        limit_hint = wx.StaticText(limit_panel, label="最大下载速度:")
        self.limit_spin = wx.SpinCtrlDouble(limit_panel, min=0.0, max=100000.0, initial=0.0, inc=0.5)
        self.limit_spin.SetDigits(1)
        self.limit_spin.SetSize((120, -1))
        self.limit_spin.SetValue(0.0)
        limit_hint2 = wx.StaticText(limit_panel, label="MB/s (0 表示不限速)")
        self.limit_apply_btn = wx.Button(limit_panel, label="应用")
        self.limit_clear_btn = wx.Button(limit_panel, label="清除限速")
        limit_sizer.Add(limit_hint, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        limit_sizer.Add(self.limit_spin, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        limit_sizer.Add(limit_hint2, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 10)
        limit_sizer.Add(self.limit_apply_btn, 0, wx.ALIGN_CENTER_VERTICAL | wx.RIGHT, 5)
        limit_sizer.Add(self.limit_clear_btn, 0, wx.ALIGN_CENTER_VERTICAL)
        limit_panel.SetSizer(limit_sizer)
        self._limit_label = self.limit_spin
        self.limit_apply_btn.Bind(wx.EVT_BUTTON, self.on_limit_apply)
        self.limit_clear_btn.Bind(wx.EVT_BUTTON, self.on_limit_clear)
        main_vbox.Add(self.limit_pane, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=5)
        self.limit_pane.Collapse()

        

        # --------------------------分片进度 --------------------------
        self.grid_pane = wx.CollapsiblePane(self.panel, label="分片进度", style=wx.CP_DEFAULT_STYLE)
        grid_panel = self.grid_pane.GetPane()
        grid_panel.SetBackgroundColour(wx.WHITE)
        grid_panel_sizer = wx.BoxSizer(wx.VERTICAL)

        self.grid_scroll = wx.ScrolledWindow(grid_panel, style=wx.VSCROLL | wx.HSCROLL)
        self.grid_scroll.SetDoubleBuffered(True)
        self.grid_scroll.SetScrollRate(GRID_CELL_SIZE, GRID_CELL_SIZE)
        self.grid_scroll.SetBackgroundColour(wx.WHITE)

        self.grid_panel = wx.Panel(self.grid_scroll)
        self.grid_panel.SetDoubleBuffered(True)
        self.grid_panel.SetBackgroundColour(wx.WHITE)
        self.grid_panel.SetBackgroundStyle(wx.BG_STYLE_PAINT)
        self.grid_panel.Bind(wx.EVT_PAINT, self.on_grid_paint)

        grid_inner_sizer = wx.BoxSizer(wx.VERTICAL)
        grid_inner_sizer.Add(self.grid_panel, proportion=1, flag=wx.EXPAND)
        self.grid_scroll.SetSizer(grid_inner_sizer)
        self.grid_scroll.SetMinSize((-1, 120))
        grid_panel_sizer.Add(self.grid_scroll, proportion=1, flag=wx.EXPAND)
        grid_panel.SetSizer(grid_panel_sizer)

     
        main_vbox.Add(self.grid_pane, proportion=2, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=5)
        self.grid_pane.Expand()  

        # -------------------------- 日志 --------------------------
        self.log_pane = wx.CollapsiblePane(self.panel, label="日志", style=wx.CP_DEFAULT_STYLE)
        log_panel = self.log_pane.GetPane()
        log_panel_sizer = wx.BoxSizer(wx.VERTICAL)
        self.log_ctrl = wx.TextCtrl(log_panel, style=wx.TE_MULTILINE | wx.TE_READONLY, size=(-1, 110))
        self.log_ctrl.SetDoubleBuffered(True)
        self.log_ctrl.SetMinSize((-1, 90))
        log_panel_sizer.Add(self.log_ctrl, proportion=1, flag=wx.EXPAND)
        log_panel.SetSizer(log_panel_sizer)
        
        main_vbox.Add(self.log_pane, proportion=1, flag=wx.EXPAND | wx.LEFT | wx.RIGHT, border=5)

        
        for _pane in (self.info_pane, self.limit_pane, self.grid_pane, self.log_pane):
            _pane.Bind(wx.EVT_COLLAPSIBLEPANE_CHANGED, lambda evt: self._relayout_on_pane_change(evt))

        # -------------------------- 按钮栏 --------------------------
        btn_box = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_pause = wx.Button(self.panel, label="暂停")
        self.btn_export = wx.Button(self.panel, label="导出.ndf")
        self.btn_pause.Bind(wx.EVT_BUTTON, self.on_pause_click)
        self.btn_export.Bind(wx.EVT_BUTTON, self.on_export_ndf_click)
        btn_box.Add(self.btn_pause, flag=wx.RIGHT, border=10)
        btn_box.Add(self.btn_export)
        main_vbox.Add(btn_box, flag=wx.ALL | wx.ALIGN_CENTER, border=6)

        if self.grid_cell_pct:
            total_cols = max(1, 400 // self.cell_w)
            total_rows = (len(self.grid_cell_pct) + total_cols - 1) // total_cols
            init_grid_w = max(total_cols * self.cell_w, 1)
            init_grid_h = max(total_rows * self.cell_h, 1)
            self.grid_scroll.SetVirtualSize((init_grid_w, init_grid_h))
            self.grid_panel.SetMinSize((init_grid_w, init_grid_h))
            self.grid_scroll.Layout()

        self.panel.SetSizer(main_vbox)
        self.panel.Layout()
      
        self._min_win_height = self.GetSize().height

        if self.ctx.file_total_size > 0:
            init_pct = min(int((self.ctx.total_downloaded / self.ctx.file_total_size) * 100), 100)
            self.global_gauge.SetValue(init_pct)
            if hasattr(self, "_info_labels") and "percent" in self._info_labels:
                self._info_labels["percent"].SetLabel(f"{init_pct}%")

        self.grid_panel.Refresh()
        self._update_info_panel()

    def append_log(self, msg: str):
        """添加日志（与 ui_push_log 函数配合使用）"""
        self.add_log(msg)

    def set_status_text(self, msg: str):
        """设置状态文本"""
        self.status_label.SetLabel(msg)

    def on_grid_paint(self, event):
        """绘制网格 - 自适应窗口大小"""
        dc = wx.AutoBufferedPaintDC(self.grid_panel)
        
        scroll_w, scroll_h = self.grid_scroll.GetClientSize()
        
        dc.SetBrush(wx.WHITE_BRUSH)
        dc.SetPen(wx.WHITE_PEN)
        panel_w, panel_h = self.grid_panel.GetClientSize()
        dc.DrawRectangle(0, 0, panel_w, panel_h)
        
        if self.is_initializing and not self.grid_cell_pct:
            dc.SetTextForeground(wx.BLACK)
            font = dc.GetFont()
            font.SetPointSize(10)
            dc.SetFont(font)
            if panel_w > 0 and panel_h > 0:
                text = "正在获取文件信息，请稍候..."
                tw, th = dc.GetTextExtent(text)
                dc.DrawText(text, (panel_w - tw) // 2, (panel_h - th) // 2)
            return
        
        if not self.grid_cell_pct:
            return
        
        if scroll_w == 0 or scroll_h == 0:
            total_cols = max(1, 400 // self.cell_w)
            total_rows = (len(self.grid_cell_pct) + total_cols - 1) // total_cols
            self.grid_scroll.SetVirtualSize((max(total_cols * self.cell_w, 1), max(total_rows * self.cell_h, 1)))
            self.grid_panel.SetMinSize((max(total_cols * self.cell_w, 1), max(total_rows * self.cell_h, 1)))
            return
        
        total_cols = max(1, scroll_w // self.cell_w)
        total_rows = (len(self.grid_cell_pct) + total_cols - 1) // total_cols
        grid_w = max(total_cols * self.cell_w, 1)
        grid_h = max(total_rows * self.cell_h, 1)
        
        # 虚拟尺寸不得小于客户区，否则 GTK 滚动条分配到负空间
        self.grid_scroll.SetVirtualSize((max(grid_w, scroll_w), max(grid_h, scroll_h)))
        self.grid_panel.SetMinSize((grid_w, max(grid_h, scroll_h)))
        self.grid_scroll.Layout()
  
        dc.SetPen(wx.GREY_PEN)
        for idx, pct in enumerate(self.grid_cell_pct):
            row = idx // total_cols
            col = idx % total_cols
            x = col * self.cell_w
            y = row * self.cell_h

            if y < panel_h and x < panel_w:
                if pct >= 100:
                    dc.SetBrush(wx.GREEN_BRUSH)
                else:
                    dc.SetBrush(wx.LIGHT_GREY_BRUSH)
                
                dc.DrawRectangle(x, y, self.cell_w - 1, self.cell_h - 1)
    
    def on_window_size(self, event):
        """窗口大小变化时刷新网格"""
        if hasattr(self, 'grid_panel') and hasattr(self, 'grid_scroll'):

            self.grid_panel.Refresh()
        
        event.Skip()
    
    def update_grid_cell(self, chunk_idx: int, pct: int):
        """更新单个网格单元"""
        if chunk_idx >= len(self.grid_cell_pct):
            return
        
        old_val = self.grid_cell_pct[chunk_idx]
        if old_val == pct:
            return
        
        self.grid_cell_pct[chunk_idx] = pct
        
        if hasattr(self, 'grid_panel'):
            self.grid_panel.Refresh()
    
    def refresh_speed_info(self, speed_str: str, elapsed: str, remain: str, global_pct: int):
        """刷新速度和信息面板"""
        self.panel.Freeze()
        self.speed_text.SetLabel(f"总速度: {speed_str}")
        self.elapsed_text.SetLabel(f"已耗时: {elapsed}")
        self.remain_text.SetLabel(f"预计剩余: {remain}")
        self.global_gauge.SetValue(global_pct)
        self._update_info_panel()
        self.panel.Thaw()

    def _relayout_on_pane_change(self, event):
        """可折叠面板展开/收起时重新排布：
        - 网格与日志均需弹性（proportion 2:1），上方面板展开时整体把下方内容下推；
        - 信息/限速面板展开时同步拉长窗口，避免内容过长挤压/裁剪下层。
        """
        pane = event.GetEventObject()
        if pane is self.info_pane or pane is self.limit_pane:
        
            wx.CallAfter(self._resize_height_for_collapsibles, True)
        self.panel.Layout()
        if hasattr(self, "grid_panel") and self.grid_panel is not None:
            self.grid_panel.Refresh()
        event.Skip()

    def _resize_height_for_collapsibles(self, relayout: bool = False):
        """根据信息/限速面板的展开状态调整窗口高度。
        展开时按面板内容高度拉长窗口，收起时收缩回基础高度。
        """
        extra = 0
        for pane in (getattr(self, "info_pane", None), getattr(self, "limit_pane", None)):
            if pane is not None and pane.IsExpanded():
                try:
                    extra += pane.GetPane().GetBestSize().height + 8
                except Exception:
                    extra += 120
        base = getattr(self, "_min_win_height", self.GetSize().height)
        w, h = self.GetSize()
        target_h = base + extra
        if abs(target_h - h) > 4:
            self.SetSize((w, max(target_h, 300)))
        if relayout:
            self.panel.Layout()

    def _update_info_panel(self):
        """刷新详细信息面板"""
        if not hasattr(self, "_info_labels"):
            return
        ctx = self.ctx
        labels = self._info_labels
        total = ctx.file_total_size
        done = ctx.total_downloaded
        pct = min(int((done / max(1, total)) * 100), 100) if total > 0 else 0
        labels["percent"].SetLabel(f"{pct}%")
        labels["size"].SetLabel(self._fmt_size(done))
        labels["total"].SetLabel(self._fmt_size(total) if total > 0 else "未知")
        labels["remaining"].SetLabel(self._fmt_size(max(0, total - done)))
        labels["threads"].SetLabel(str(ctx.jobs))
        chunk_list = ctx.chunk_task_list or []
        labels["chunk"].SetLabel(f"{sum(1 for t in chunk_list if t.finished)}/{len(chunk_list)}")
        labels["save_path"].SetLabel(ctx.save_path or "--")
        labels["filename"].SetLabel(ctx.filename or "--")
        if "disk_free" in labels:
            try:
                free = get_disk_free_bytes(os.path.join(ctx.save_path, ctx.filename))
                labels["disk_free"].SetLabel(self._fmt_size(free))
            except Exception:
                labels["disk_free"].SetLabel("--")
        # 标签内容长度可能变化，展开时触发一次布局以适配长宽
        if hasattr(self, "info_pane") and self.info_pane.IsExpanded():
            self.info_pane.GetPane().Layout()

    def on_limit_apply(self, event):
        """应用限速设置"""
        try:
            mb = float(self.limit_spin.GetValue())
        except Exception:
            mb = 0.0
        ctx = self.ctx
        if mb <= 0:
            self.on_limit_clear(event)
            return
        ctx.speed_limit_bps = mb * 1024 * 1024
  
        if ctx.rate_lock:
            with ctx.rate_lock:
                ctx.rate_last_refill = time.time()
        self.status_label.SetLabel(f"已限速: {mb:.2f} MB/s")
        self.add_log(f"已设置下载速度上限: {mb:.2f} MB/s")

    def on_limit_clear(self, event):
        """清除限速"""
        ctx = self.ctx
        ctx.speed_limit_bps = 0.0
        if ctx.rate_lock:
            with ctx.rate_lock:
                ctx.rate_last_refill = 0.0
        self.limit_spin.SetValue(0.0)
        self.status_label.SetLabel("不限速")
        self.add_log("已取消下载速度限制")

    def add_log(self, text: str):
        """添加日志（_on_init_failed 在 ui 布局完成前也可能调用，需容错）"""
        if not hasattr(self, "log_ctrl") or self.log_ctrl is None:
            return
        current_time = time.strftime("%H:%M:%S", time.localtime())
        try:
            self.log_ctrl.AppendText(f"[{current_time}] {text}\n")
   
            if hasattr(self, "log_pane") and self.log_pane.IsExpanded():
                self.log_ctrl.ShowPosition(self.log_ctrl.GetLastPosition())
        except Exception:
            pass
    
    def on_pause_click(self, event):
        """暂停/恢复 切换：暂停时停止分片线程并保存断点，恢复时续传，全程不弹窗。"""
        if not self.ctx:
            return
        ctx = self.ctx
        if not ctx.pause_requested:
            # ---------- 暂停 ----------
            ctx.pause_requested = True
            self.btn_pause.SetLabel("正在暂停...")
            self.btn_pause.Enable(False)
            self.btn_export.Enable(False)
            self.status_label.SetLabel("正在暂停并保存进度...")
            self.panel.Layout()
            if ctx.stop_event:
                ctx.stop_event.set()
                kill_active_curls(ctx)
        else:
            # ---------- 恢复 ----------
            wx.CallAfter(self._resume_download)

    def on_paused(self):
        """调度线程确认暂停后回调：把按钮恢复为“恢复”等待续传。"""
        if not self.ctx or not self.ctx.pause_requested:
            return
        self.btn_pause.SetLabel("恢复")
        self.btn_pause.Enable(True)
        self.btn_export.Enable(True)
        self.set_status_text("已暂停，点击“恢复”继续下载")
        self.panel.Layout()

    def _resume_download(self):
        ctx = self.ctx
        if not ctx or not ctx.pause_requested:
            return
        ctx.pause_requested = False

        ctx.start_ts = time.time()
        ctx.last_speed_calc_ts = ctx.start_ts
        ctx.last_total_bytes = ctx.total_downloaded
        ctx.last_avg_speed = 0.0
        if ctx.stop_event:
            ctx.stop_event.clear()
        self.btn_pause.SetLabel("暂停")
        self.btn_pause.Enable(True)
        self.btn_export.Enable(True)
        self.status_label.SetLabel("正在恢复下载...")
        self.panel.Layout()
        self.start_schedule_thread()

    def on_export_ndf_click(self, event):
        """导出.ndf文件 - 立即停止下载，后台导出带进度"""
        try:
            if self.ctx.stop_event:
                self.ctx.stop_event.set()
                kill_active_curls(self.ctx)
            
            self.btn_export.Enable(False)
            self.btn_pause.Enable(False)
            self.status_label.SetLabel("正在停止下载并准备导出...")
            self.panel.Layout()
            
            dump_progress_json(self.ctx)
            
            with wx.DirDialog(self, "选择导出目录", style=wx.DD_DEFAULT_STYLE) as dlg:
                if dlg.ShowModal() == wx.ID_OK:
                    export_save_path = dlg.GetPath()
                    
                    export_dialog = wx.ProgressDialog(
                        "导出中",
                        "正在打包下载文件...",
                        maximum=100,
                        parent=self
                    )
                    export_dialog.SetRange(100)
                    
                    def do_export():
                        try:
                            ndf_full_path = os.path.join(export_save_path, f"{self.ctx.filename}{NDF_SUFFIX}")
                            target_file = os.path.join(self.ctx.save_path, self.ctx.filename)
                            progress_path = self.ctx.ndf_progress_path
                            
                            file_size = os.path.getsize(target_file) if os.path.exists(target_file) else 0
                            chunk_size = max(1024 * 1024, file_size // 50) if file_size > 0 else 1024 * 1024
                            current_pos = 0
                            
                            def update_export_progress(pct):
                                wx.CallAfter(export_dialog.Update, pct)
                            
                            import io
                            with zipfile.ZipFile(ndf_full_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                                if os.path.exists(target_file):
                                    file_info = zipfile.ZipInfo(self.ctx.filename)
                                    file_info.compress_type = zipfile.ZIP_DEFLATED
                                    with open(target_file, "rb") as f_src:
                                        with zf.open(file_info, 'w') as f_dst:
                                            while True:
                                                buf = f_src.read(chunk_size)
                                                if not buf:
                                                    break
                                                f_dst.write(buf)
                                                current_pos += len(buf)
                                                pct = min(95, int((current_pos / max(1, file_size)) * 95))
                                                update_export_progress(pct)
                                
                                if os.path.exists(progress_path):
                                    with open(progress_path, "rb") as pf:
                                        zf.writestr(PROGRESS_JSON_NAME, pf.read())
                            
                            update_export_progress(99)
                            time.sleep(0.2)
                            wx.CallAfter(self._on_export_done, export_dialog, ndf_full_path, True)
                        except Exception as e:
                            wx.CallAfter(self._on_export_done, export_dialog, str(e), False)
                    
                    threading.Thread(target=do_export, daemon=True).start()
                else:
                    self.btn_export.Enable()
                    self.btn_pause.Enable()
                    self.status_label.SetLabel("准备初始化下载...")
        except Exception as e:
            wx.MessageBox(f"导出失败: {str(e)}", "错误", wx.OK | wx.ICON_ERROR)
            self.btn_export.Enable()
            self.btn_pause.Enable()

    def _on_export_done(self, export_dialog, result, success):
        """导出完成回调"""
        try:
            export_dialog.Update(100)
            wx.Yield()
            export_dialog.Update(101)
            export_dialog.Hide()
            export_dialog.Destroy()
        except Exception:
            pass
        
        if success:
            self.status_label.SetLabel("导出完成")
            wx.MessageBox(f"导出成功！\n文件路径: {result}", "导出成功", wx.OK)
            
            target_file = os.path.join(self.ctx.save_path, self.ctx.filename)
            if os.path.exists(target_file):
                dlg = wx.MessageDialog(
                    self,
                    f"是否删除原下载文件？\n\n源文件: {target_file}\n.ndf 文件已包含该内容。",
                    "保留源文件",
                    wx.YES_NO | wx.ICON_QUESTION
                )
                if dlg.ShowModal() == wx.ID_NO:
                    safe_delete_file(target_file)
                    if os.path.exists(self.ctx.ndf_progress_path):
                        safe_delete_file(self.ctx.ndf_progress_path)
                dlg.Destroy()
        else:
            self.status_label.SetLabel("导出失败")
            wx.MessageBox(f"导出失败: {result}", "错误", wx.OK | wx.ICON_ERROR)
        
        self.Close()


    def shutdown_targets(self):
        return []

    def on_window_close(self, event):
        """窗口关闭处理"""
        ctx = self.ctx

        if ctx._completion_handled:
            self.Destroy()
            return

        is_completed = ctx.download_completed
        if not is_completed:
            if ctx.file_total_size > 0 and ctx.total_downloaded >= ctx.file_total_size:
                all_done = all(t.finished for t in ctx.chunk_task_list) if ctx.chunk_task_list else True
                if all_done:
                    is_completed = True
                    ctx.download_completed = True
            elif ctx.file_total_size <= 0 and ctx.chunk_task_list:
                all_done = all(t.finished for t in ctx.chunk_task_list)
                if all_done and ctx.total_downloaded > 0:
                    is_completed = True
                    ctx.download_completed = True

        if is_completed:
            dump_progress_json(ctx)
            self._handle_completed_close()
            return

        dump_progress_json(ctx)
        if ctx.stop_event:
            ctx.stop_event.set()
            kill_active_curls(ctx)

        try:
            import Shutdown as _SD
            if _SD.is_started():
                if ctx.completion_callback:
                    try:
                        ctx.completion_callback(success=False, size=0)
                    except Exception:
                        pass
                self.Destroy()
                return
        except Exception:
            pass

        if ctx.original_ndf_path and os.path.exists(ctx.original_ndf_path):
            dlg = wx.MessageDialog(
                self,
                f"是否将当前进度写回原 NDF 文件？\n\n"
                f"原文件: {ctx.original_ndf_path}\n"
                f"将使用当前下载进度覆盖原 NDF 内容。",
                "更新 NDF",
                wx.YES_NO | wx.ICON_QUESTION
            )
            result = dlg.ShowModal()
            dlg.Destroy()
            
            if result == wx.ID_YES:
                self._update_ndf_and_close()
                return
        
        if ctx.completion_callback:
            try:
                ctx.completion_callback(success=False, size=0)
            except Exception:
                pass
        
        self.Destroy()
    
    def _handle_completed_close(self):
        """下载完成"""
        ctx = self.ctx

        if ctx._completion_handled:
            self.Destroy()
            return

        ctx._completion_handled = True


        if ctx.ndf_extracted_dir and os.path.exists(ctx.ndf_extracted_dir):
            src_file = os.path.join(ctx.ndf_extracted_dir, ctx.filename)
            dst_file = os.path.join(ctx.save_path, ctx.filename)
            
            if os.path.exists(src_file) and src_file != dst_file:
                self._move_file_with_progress(src_file, dst_file, "移动文件到保存目录")
            

            shutil.rmtree(ctx.ndf_extracted_dir, ignore_errors=True)
            ctx.ndf_extracted_dir = ""

        try:
            import Shutdown as _SD
            _quitting = _SD.is_started()
        except Exception:
            _quitting = False

        if not _quitting and ctx.original_ndf_path and os.path.exists(ctx.original_ndf_path):
            dlg = wx.MessageDialog(
                self,
                f"下载完成！是否删除原 NDF 文件？\n\n"
                f"原文件: {ctx.original_ndf_path}\n"
                f"下载文件已保存到: {ctx.save_path}",
                "删除 NDF",
                wx.YES_NO | wx.ICON_QUESTION
            )
            result = dlg.ShowModal()
            dlg.Destroy()
            
            if result == wx.ID_YES:
                safe_delete_file(ctx.original_ndf_path)
                if os.path.exists(ctx.ndf_progress_path):
                    safe_delete_file(ctx.ndf_progress_path)
        

        if ctx.completion_callback:
            try:
                ctx.completion_callback(success=False, size=0)
            except Exception:
                pass
        
        self.Destroy()
    
    def _move_file_with_progress(self, src, dst, title):
        """带进度的文件移动"""
        file_size = os.path.getsize(src)
        chunk_size = max(1024 * 1024, file_size // 50) if file_size > 0 else 1024 * 1024
        current_pos = 0
        
        progress_dlg = wx.ProgressDialog(
            title,
            "正在移动文件...",
            maximum=100,
            parent=self
        )
        progress_dlg.SetRange(100)
        
        try:
            if os.path.exists(dst):
                os.remove(dst)
            
            with open(src, "rb") as f_src:
                with open(dst, "wb") as f_dst:
                    while True:
                        buf = f_src.read(chunk_size)
                        if not buf:
                            break
                        f_dst.write(buf)
                        current_pos += len(buf)
                        pct = min(99, int((current_pos / max(1, file_size)) * 99))
                        progress_dlg.Update(pct)
                        wx.Yield()
            
            progress_dlg.Update(100)
            wx.Yield()
        except Exception:
            pass
        finally:
            try:
                progress_dlg.Update(100)
                progress_dlg.Hide()
                progress_dlg.Destroy()
            except Exception:
                pass
    
    def _update_ndf_and_close(self):
        """后台更新 NDF，完成后关闭窗口"""
        ctx = self.ctx

        ctx._completion_handled = True

        ndf_path = ctx.original_ndf_path
        target_file = os.path.join(ctx.save_path, ctx.filename)
        
        file_size = os.path.getsize(target_file) if os.path.exists(target_file) else 0
        chunk_size = max(1024 * 1024, file_size // 50) if file_size > 0 else 1024 * 1024
        
        progress_dlg = wx.ProgressDialog(
            "更新 NDF",
            "正在重新打包下载进度...",
            maximum=100,
            parent=self
        )
        progress_dlg.SetRange(100)
        
        self._ndf_update_done = False
        self._ndf_update_success = False
        self._ndf_update_result = ""
        
        def do_update():
            try:
                tmp_ndf = ndf_path + ".tmp"
                current_pos = 0
                with zipfile.ZipFile(tmp_ndf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    if os.path.exists(target_file):
                        file_info = zipfile.ZipInfo(ctx.filename)
                        file_info.compress_type = zipfile.ZIP_DEFLATED
                        with open(target_file, "rb") as f_src:
                            with zf.open(file_info, 'w') as f_dst:
                                while True:
                                    buf = f_src.read(chunk_size)
                                    if not buf:
                                        break
                                    f_dst.write(buf)
                                    current_pos += len(buf)
                                    pct = min(95, int((current_pos / max(1, file_size)) * 95))
                                    wx.CallAfter(progress_dlg.Update, pct)
                    
                    if os.path.exists(ctx.ndf_progress_path):
                        with open(ctx.ndf_progress_path, "rb") as pf:
                            zf.writestr(PROGRESS_JSON_NAME, pf.read())
                
                wx.CallAfter(progress_dlg.Update, 99)
                time.sleep(0.1)
                
                if os.path.exists(ndf_path):
                    os.remove(ndf_path)
                shutil.move(tmp_ndf, ndf_path)
                
                self._ndf_update_success = True
                self._ndf_update_result = ndf_path
            except Exception as e:
                if os.path.exists(ndf_path + ".tmp"):
                    os.remove(ndf_path + ".tmp")
                self._ndf_update_success = False
                self._ndf_update_result = str(e)
            finally:
                self._ndf_update_done = True
        
        threading.Thread(target=do_update, daemon=True).start()
        
      
        while not self._ndf_update_done:
            wx.Yield()
            time.sleep(0.05)
        
        try:
            progress_dlg.Update(100)
            wx.Yield()
            progress_dlg.Update(100)
            progress_dlg.Hide()
            progress_dlg.Destroy()
        except Exception:
            pass
        
        if self._ndf_update_success:
            wx.MessageBox(f"NDF 文件已更新！\n路径: {self._ndf_update_result}", "更新成功", wx.OK)
        else:
            wx.MessageBox(f"NDF 更新失败: {self._ndf_update_result}", "错误", wx.OK | wx.ICON_ERROR)
        
        # 清理
        if ctx.ndf_extracted_dir and os.path.exists(ctx.ndf_extracted_dir):
            shutil.rmtree(ctx.ndf_extracted_dir, ignore_errors=True)
            ctx.ndf_extracted_dir = ""
        
        if ctx.completion_callback:
            try:
                ctx.completion_callback(success=False, size=0)
            except Exception:
                pass
        
        self.Destroy()

    def start_schedule_thread(self):
        """启动调度线程"""

        download_thread = threading.Thread(target=schedule_download_task, args=(self.ctx,))
        download_thread.daemon = True
        register_thread(download_thread)
        download_thread.start()
# -------------------------- 对外唯一入口函数 Download --------------------------
def Download(
    uuid: str,
    URL: str,                    # 文件下载链接
    SavePath: str,               # 文件保存目录
    FileName: str,               # 输出文件名
    Jobs: int = 8,               # 并发分片线程数
    Size: int = 10 * 1024 * 1024,# 单分片字节大小 默认10MB
    Head: dict = None,           # HTTP请求头字典
    Cache: float = 32.0,         # 内存缓冲MB
    Run: str = None,             # 完成动作 Open/Shutdown
    disable_ssl: bool = False,   # 关闭SSL校验
    completion_callback = None,  # 完成回调
    ResumePath: str = ""  ,       # 断点续传JSON路径
     SpeedUnit: str = "MB/s"
):
    os.makedirs(SavePath, exist_ok=True)
    if Jobs > 128:
        wx.MessageBox("并发线程最大限制128，已自动修正为128", "参数警告", wx.OK)
        Jobs = 128
    if Jobs < 1:
        Jobs = 1
    # 依据下载 URL 自动解析站点式请求头（全局默认+命中的站点规则），
    # 与调用方显式传入的 Head 合并，显式传入的优先级最高。
    try:
        import SiteHeaders
        Head = SiteHeaders.resolve_headers(URL, FileName, SavePath, Head)
    except Exception:
        pass
    download_ctx = init_download_context(
        url=URL,
        save_path=SavePath,
        filename=FileName,
        jobs=Jobs,
        chunk_size=Size,
        headers=Head,
        cache_mb=Cache,
        run_after=Run,
        disable_ssl=disable_ssl,
        completion_callback=completion_callback,
        resume_json_path=ResumePath,
        uuid=uuid,
        speed_unit=SpeedUnit
    )
    app = wx.App(False)
    frame = DownloadFrame(ctx=download_ctx)
    
    def _bg_fetch_and_start():
        try:
            fetch_file_size_and_setup_chunks(download_ctx)
            wx.CallAfter(frame.setup_grid_and_start)
        except Exception as e:
            err_msg = f"获取文件信息失败: {str(e)}"
            print(err_msg)
            download_ctx.info_error = download_ctx.info_error or str(e)
            wx.CallAfter(frame._on_init_failed, err_msg)
    
    threading.Thread(target=_bg_fetch_and_start, daemon=True).start()
    app.MainLoop()

# -------------------------- 断点续传恢复入口 --------------------------
def _safe_message(msg, title="提示", style=wx.OK):
    if wx.GetApp() is not None:
        wx.MessageBox(msg, title, style)
    else:
        print(f"[{title}] {msg}")


def _ui_fail_warning(ctx, msg, title="下载失败", style=wx.OK | wx.ICON_ERROR):
    """后台下载线程内安全地弹出失败提示（通过 wx.CallAfter 切回主线程）。"""
    if wx.GetApp() is not None:
        wx.CallAfter(wx.MessageBox, msg, title, style)
    else:
        print(f"[{title}] {msg}")

def ResumeDownload(
    ResumePath: str,            # .ndf 文件路径
    SavePath: str = "",         
    uuid: str = "",
    SpeedUnit: str = "MB/s",
    completion_callback = None,
    Jobs: int = 0,              # 可选：覆盖线程数，0 表示使用进度文件中的值
    Size: int = 0,              # 可选：覆盖单分片大小，0 表示使用进度文件中的值
    Cache: float = 0.0,         # 可选：覆盖缓存大小(MB)，0 表示使用默认 32MB
    Head: dict = None,          # 可选：自定义请求头
    disable_ssl: bool = False,  # 可选：关闭SSL校验
    InputPath: str = ""         # 可选：恢复对话框中填入的保存路径（优先使用）
) -> bool:
    """
    断点续传恢复函数
    - 支持 .ndf 文件（自动解压导入）
    - 支持 .json 进度文件（直接恢复）
    - Jobs/Size/Cache/Head/disable_ssl 传入则覆盖进度文件中的旧值
    - InputPath 为用户在恢复界面填入的保存路径，优先于其他路径
    返回是否成功启动续传
    """
    try:
        app = wx.App(False)
    except Exception:
        app = wx.GetApp()
    
    resume_json_path = ""
    extracted_dir = ""
    progress_data = {}


    if ResumePath.lower().endswith(NDF_SUFFIX):
        # 解压
        extracted_dir = tempfile.mkdtemp(prefix="ndf_resume_")
        success, progress_data = import_ndf(ResumePath, extracted_dir)
        if not success:
            _safe_message("NDF文件导入失败，文件可能已损坏", "恢复失败", wx.OK | wx.ICON_ERROR)
            if app:
                app.MainLoop()
            return False

        resume_json_path = os.path.join(extracted_dir, PROGRESS_JSON_NAME)
    elif ResumePath.lower().endswith(".json"):

        if not os.path.exists(ResumePath):
            _safe_message(f"进度文件不存在: {ResumePath}", "恢复失败", wx.OK | wx.ICON_ERROR)
            if app:
                app.MainLoop()
            return False
        progress_data = load_progress_json(ResumePath)
        resume_json_path = ResumePath
    else:
        _safe_message("无效的恢复文件类型，请使用 .ndf 或 .json 文件", "恢复失败", wx.OK | wx.ICON_ERROR)
        if app:
            app.MainLoop()
        return False


    if not progress_data or "url" not in progress_data:
        _safe_message("进度文件损坏或缺少必要信息", "恢复失败", wx.OK | wx.ICON_ERROR)

        if extracted_dir and os.path.exists(extracted_dir):
            shutil.rmtree(extracted_dir, ignore_errors=True)
        if app:
            app.MainLoop()
        return False


    url = progress_data["url"]
    # 优先使用重定向解析后的最终地址恢复，避免反复重定向或短链接过期导致恢复失败
    if progress_data.get("resolved_url") and progress_data["resolved_url"] != url:
        url = progress_data["resolved_url"]
    original_save_path = progress_data.get("save_path", "")
    filename = progress_data["filename"]
    file_total_size = progress_data.get("file_total_size", 0)


    jobs = Jobs if Jobs > 0 else progress_data.get("jobs", 8)
    chunk_size = Size if Size > 0 else progress_data.get("chunk_size", 10 * 1024 * 1024)
    cache_mb = Cache if Cache > 0 else 32.0
    headers = Head if Head else {}
    # 依据 URL 解析站点式请求头，合并调用方显式 Head
    try:
        import SiteHeaders
        headers = SiteHeaders.resolve_headers(url, filename, headers.get("__save_path", "") or original_save_path, headers)
    except Exception:
        pass


    if jobs > 128:
        _safe_message("并发线程最大限制128，已自动修正为128", "参数警告", wx.OK)
        jobs = 128
    if jobs < 1:
        jobs = 1

   
    if InputPath:
        final_save_path = InputPath
    elif SavePath:
        final_save_path = SavePath
    elif ResumePath.lower().endswith(NDF_SUFFIX):
        final_save_path = os.path.dirname(os.path.abspath(ResumePath))
    elif original_save_path:
        final_save_path = original_save_path
    else:
        final_save_path = os.getcwd()
    
    os.makedirs(final_save_path, exist_ok=True)
    

    ndf_file_was_moved = False
    if extracted_dir:
        src_file = os.path.join(extracted_dir, filename)
        dst_file = os.path.join(final_save_path, filename)
        if os.path.exists(src_file):
            if not os.path.exists(dst_file):
                shutil.move(src_file, dst_file)
                ndf_file_was_moved = True
            elif os.path.isdir(dst_file):
                shutil.rmtree(dst_file, ignore_errors=True)
                shutil.move(src_file, dst_file)
                ndf_file_was_moved = True
            elif os.path.getsize(src_file) != os.path.getsize(dst_file):
                os.remove(dst_file)
                shutil.move(src_file, dst_file)
                ndf_file_was_moved = True
            else:
                ndf_file_was_moved = True
        

        if os.path.exists(resume_json_path):
            dst_json = os.path.join(final_save_path, f"{filename}_{PROGRESS_JSON_NAME}")
            shutil.copy2(resume_json_path, dst_json)
            resume_json_path = dst_json
    
    save_path = final_save_path


    target_file = os.path.join(save_path, filename)
    if not os.path.exists(target_file):
   
        if extracted_dir and os.path.exists(extracted_dir):
            src_file_check = os.path.join(extracted_dir, filename)
            if os.path.exists(src_file_check):
                _safe_message(
                    f"文件移动失败！源文件仍在: {src_file_check}\n"
                    f"目标位置: {target_file}",
                    "恢复失败", wx.OK | wx.ICON_ERROR
                )
                shutil.rmtree(extracted_dir, ignore_errors=True)
                if app:
                    app.MainLoop()
                return False
        
        _safe_message(
            f"未找到已下载的文件: {target_file}\n"
            f"请确保下载文件与进度文件在同一目录下",
            "恢复失败", wx.OK | wx.ICON_ERROR
        )
        if extracted_dir and os.path.exists(extracted_dir):
            shutil.rmtree(extracted_dir, ignore_errors=True)
        if app:
            app.MainLoop()
        return False

    os.makedirs(save_path, exist_ok=True)
    download_ctx = init_download_context(
        url=url,
        save_path=save_path,
        filename=filename,
        jobs=jobs,
        chunk_size=chunk_size,
        headers=headers,
        cache_mb=cache_mb,
        run_after=None,
        disable_ssl=disable_ssl,
        completion_callback=completion_callback,
        resume_json_path=resume_json_path,
        uuid=uuid,
        speed_unit=SpeedUnit
    )
    fetch_file_size_and_setup_chunks(download_ctx)
    
    if ResumePath.lower().endswith(NDF_SUFFIX):
        download_ctx.original_ndf_path = ResumePath

        if not ndf_file_was_moved:
            download_ctx.ndf_extracted_dir = extracted_dir
        else:
         
            download_ctx.ndf_extracted_dir = ""

            if os.path.exists(extracted_dir):
                shutil.rmtree(extracted_dir, ignore_errors=True)
                extracted_dir = ""


    if not download_ctx.chunk_task_list:
        _safe_message("恢复失败：无法创建分片任务", "恢复失败", wx.OK | wx.ICON_ERROR)
        if extracted_dir and os.path.exists(extracted_dir):
            shutil.rmtree(extracted_dir, ignore_errors=True)
        if app:
            app.MainLoop()
        return False


    if app is None:
        app = wx.GetApp()
    if app is None:
        app = wx.App(False)
    resume_frame = DownloadFrame(ctx=download_ctx)
    # fetch_file_size_and_setup_chunks 已同步执行并完成分片，此处需手动启动调度线程，
    # 否则窗口会一直停留在“正在获取文件信息”而无法开始下载。
    wx.CallAfter(resume_frame.setup_grid_and_start)
    app.MainLoop()

  
    if extracted_dir and os.path.exists(extracted_dir):
        shutil.rmtree(extracted_dir, ignore_errors=True)
    
    return True

# -------------------------- 测试入口 --------------------------
if __name__ == "__main__":

    if input("是否测试下载？(y/n)") == "y":
        print("测试下载模式")
        test_url = ""
        test_save = ""
        test_name = ""
        custom_header = {
            "User-Agent": "Mozilla/5.0 Windows MultiDownloader"
        }
        Download(
            uuid="11",
            URL=test_url,
            SavePath=test_save,
            FileName=test_name,
            Jobs=18,
            Size=1*1024*1024,
            Head=custom_header,
            Cache=10,
            Run=None,
            disable_ssl=True,
            SpeedUnit="MiB"
        )
    else:
        ResumeDownload("", Jobs=16, Cache=20.0)