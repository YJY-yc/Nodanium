import os
import re
import shutil
import subprocess
import threading
from typing import Dict, List, Optional, Tuple


def find_ffmpeg() -> Optional[str]:
    exe = shutil.which("ffmpeg")
    if exe:
        return exe
    here = os.path.dirname(os.path.abspath(__file__))
    for name in ("ffmpeg.exe", "ffmpeg"):
        for d in (os.path.join(here, "bin"), os.path.join(here, "ffmpeg"), here):
            p = os.path.join(d, name)
            if os.path.isfile(p):
                return p
    return None


def _norm(path: str) -> str:
    return os.path.normcase(os.path.abspath(path or ""))


def is_subset_pair(a: str, b: str) -> bool:
    if not a or not b:
        return False
    if _norm(a) == _norm(b):
        return False
    na, nb = _norm(a), _norm(b)
    shorter, longer = (na, nb) if len(na) <= len(nb) else (nb, na)
    return longer.startswith(shorter)


def probe_streams(path: str, exe: Optional[str] = None) -> Tuple[bool, str, float]:
    exe = exe or find_ffmpeg()
    if not exe:
        return False, "", 0.0
    ffprobe = os.path.join(os.path.dirname(exe), "ffprobe.exe" if os.name == "nt" else "ffprobe")
    if not os.path.isfile(ffprobe):
        ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return False, "", 0.0
    try:
        out = subprocess.run([ffprobe, "-v", "error", "-show_entries", "stream=codec_type:format=duration",
                              "-of", "default=nw=1", path], capture_output=True, text=True, timeout=30)
        kind = ""
        for line in out.stdout.splitlines():
            if line.startswith("codec_type="):
                val = line.split("=", 1)[1].strip()
                if val == "audio":
                    kind = "audio"
                elif val == "video" and kind != "video":
                    kind = "video"
        dur = 0.0
        m = re.search(r"duration=([\d.]+)", out.stdout)
        if m:
            dur = float(m.group(1))
        return bool(kind), kind, dur
    except Exception:
        return False, "", 0.0


def merge_pair(video_path: str, audio_path: str, out_path: str, exe: Optional[str] = None,
               timeout: int = 600) -> Tuple[bool, str]:
    exe = exe or find_ffmpeg()
    if not exe:
        return False, "未找到 ffmpeg，请安装到 PATH 或放在 bin/ 目录"
    cmd = [exe, "-y", "-loglevel", "error", "-i", video_path, "-i", audio_path,
           "-c", "copy", "-movflags", "+faststart", out_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if proc.returncode != 0:
            return False, (proc.stderr or "").strip()[:300]
        if not os.path.isfile(out_path) or os.path.getsize(out_path) <= 0:
            return False, "输出文件为空"
        return True, ""
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


def group_pairs(files: List[str]) -> List[Tuple[str, str]]:
    pairs: List[Tuple[str, str]] = []
    used = set()
    names = sorted(files)
    for i, a in enumerate(names):
        if a in used:
            continue
        ok_a, kind_a, dur_a = probe_streams(a)
        for b in names[i + 1:]:
            if b in used:
                continue
            ok_b, kind_b, dur_b = probe_streams(b)
            if kind_a and kind_b and kind_a != kind_b:
                if abs(dur_a - dur_b) <= max(2.0, 0.02 * max(dur_a, dur_b)):
                    v, aud = (a, b) if kind_a == "video" else (b, a)
                    pairs.append((v, aud))
                    used.add(a)
                    used.add(b)
                    break
    return pairs


def file_complete(path: str, exe: Optional[str] = None) -> bool:
    try:
        if not os.path.isfile(path) or os.path.getsize(path) < 1024:
            return False
    except Exception:
        return False
    ok, kind, dur = probe_streams(path, exe)
    return bool(ok and dur > 0)


def _size(path: str) -> int:
    try:
        return os.path.getsize(path)
    except Exception:
        return -1


def start_watcher(directory: str, expected: int = 0, timeout: float = 3600.0,
                  on_done=None, on_log=None, delete_source: bool = False,
                  poll: float = 2.0, settle: float = 5.0) -> threading.Thread:
    directory = os.path.abspath(directory or "")

    def log(msg: str) -> None:
        if on_log:
            try:
                on_log(msg)
            except Exception:
                pass

    def worker() -> None:
        import time
        exe = find_ffmpeg()
        if not exe:
            log("未找到 ffmpeg，跳过合并（请安装 ffmpeg 或放入 bin/ 目录）")
            return
        deadline = time.time() + timeout
        done = set()
        last_sizes = {}
        last_change = {}
        while time.time() < deadline:
            try:
                names = sorted(fn for fn in os.listdir(directory) if fn.lower().endswith(".m4s"))
            except Exception:
                names = []
            files = [os.path.join(directory, fn) for fn in names
                     if os.path.isfile(os.path.join(directory, fn))]
            now = time.time()
            stable = []
            for p in files:
                sz = _size(p)
                if sz != last_sizes.get(p):
                    last_sizes[p] = sz
                    last_change[p] = now
                elif sz > 0 and now - last_change.get(p, 0) >= settle:
                    stable.append(p)
            complete = [p for p in stable if file_complete(p, exe)]
            pairs = group_pairs(complete)
            for pair in pairs:
                if pair in done:
                    continue
                video, audio = pair
                base = os.path.splitext(os.path.basename(video))[0]
                base = re.sub(r"(_(video|audio|v|a))$", "", base, flags=re.I)
                out = os.path.join(directory, base + ".mp4")
                log(f"合并: {os.path.basename(video)} + {os.path.basename(audio)} -> {os.path.basename(out)}")
                ok, err = merge_pair(video, audio, out, exe=exe)
                if ok:
                    log(f"合并完成: {os.path.basename(out)}")
                    done.add(pair)
                    if delete_source:
                        try:
                            os.remove(video)
                            os.remove(audio)
                            log(f"已删除原文件: {os.path.basename(video)}, {os.path.basename(audio)}")
                        except Exception as e:
                            log(f"删除原文件失败: {e}")
                else:
                    log(f"合并失败: {os.path.basename(out)}: {err}")
            if expected and len(files) >= expected and len(complete) >= expected and \
                    all(p in done for p in pairs) and len(pairs) >= expected:
                break
            if not files and now - last_change.get("_none", now) > 120:
                pass
            time.sleep(poll)

    t = threading.Thread(target=worker, name="crawl-ffmpeg-merge", daemon=True)
    t.start()
    return t
