# Copyright (c) 2023-2026 YUJY(YJY-yc)
# This file is licensed under the MIT License.
# SPDX-License-Identifier: MIT
import logging
vision = "4.0.2.0"
logging.info('窗口模块启动')
import wx
import os
import time
from os import makedirs
import json
import sys
import threading
import platform
import wx.adv
import ProcUtil
import StartupMgr

ChatPort=None



url_text_1, filename_text_1 = "", ""

listbook=None
url_text_analyze=None
time_ctrl=None



sys_type = platform.system()


def restart_as_elevated():
    import subprocess
    try:
        StartupMgr.clear_locks()
    except Exception as e:
        logging.warning(f"释放单实例锁失败: {e}")

    if getattr(sys, 'frozen', False):
        exe = os.path.abspath(sys.executable)
        args = list(sys.argv[1:])
        workdir = os.path.dirname(exe)
    else:
        exe = os.path.abspath(sys.executable)
        script = os.path.abspath(sys.argv[0])
        args = [script] + [a for a in sys.argv[1:] if os.path.abspath(a) != script]
        workdir = os.path.dirname(script)

    if not os.path.exists(exe):
        wx.MessageBox(f"可执行文件不存在：\n{exe}", "错误", wx.OK | wx.ICON_ERROR)
        return

    if sys_type == "Windows":
        import ctypes
        params = subprocess.list2cmdline(args)
        ret = ctypes.windll.shell32.ShellExecuteW(
            None, "runas", exe, params, workdir, 1)
        code = int(ret) if ret is not None else 0
        if code <= 32:
            if code == 1223:
                wx.MessageBox("已取消提权。", "提示", wx.OK | wx.ICON_INFORMATION)
            else:
                wx.MessageBox(f"提权启动失败（代码 {code}）。", "错误", wx.OK | wx.ICON_ERROR)
            return
    else:
        cmd = [exe] + args
        try:
            subprocess.Popen(["pkexec"] + cmd)
        except FileNotFoundError:
            wx.MessageBox("未找到 pkexec，请手动以 root 运行。", "错误", wx.OK | wx.ICON_ERROR)
            return
    logging.info(f'以特权身份重启: {exe} {args}')
    try:
        import Shutdown as _Shutdown
        _Shutdown.request_restart(frame)
    except Exception:
        sys.exit(0)


if sys_type == "Windows":
    roaming_path = os.getenv('APPDATA', '')
    target_folder = os.path.join(roaming_path, "Nodanium")
elif sys_type == "Linux":
    home_path = os.path.expanduser("~")
    target_folder = os.path.join(home_path, ".Nodanium")
else:
    target_folder = os.path.join(os.path.expanduser("~"), ".Nodanium")

if not os.path.exists(target_folder):
    os.makedirs(target_folder)
print(target_folder)


dir_file = os.path.join(target_folder, "dir.txt")
if not os.path.exists(dir_file):
    if sys_type == "Windows":
        default_dir = "D:/Downloads/"
    else:
        default_dir = os.path.join(os.path.expanduser("~"), "Downloads") + "/"
    with open(dir_file, "w") as f:
        f.write(default_dir)

with open(dir_file, "r") as f:
    dirs = f.read()

if dirs == "":
    if sys_type == "Windows":
        dirs = "D:/Downloads/"
    else:
        dirs = os.path.join(os.path.expanduser("~"), "Downloads") + "/"
    with open(dir_file, "w") as f:
        f.write(dirs)
print(dirs)
try:
    makedirs(dirs)
except:
    pass
    
try:
    makedirs(dirs+"temp/")
except:
        pass
config = {
    'font_size': 17,
    'list_button_size': 15,
    'font_name': "微软雅黑",
    'size': (300, 30),
    'size_button': (100, 30),
    'window_pos': (100, 20),  
    'window_size': [1020, 700],
    'sidebar_width': 160,
    'high_dpi':True,
    'share_path': os.path.join(os.path.expanduser("~"), "SharedFiles") if sys.platform.startswith('linux') else "D:/SharedFiles",
    'default_port':1524,
    'auto_open_browser':True
}

if not os.path.exists(target_folder):
    os.makedirs(target_folder)

config_path = os.path.join(target_folder, "config.json")
if os.path.exists(config_path):
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            config.update(json.load(f))
    except:
       
        pass
else:
   
    with open(config_path, 'w', encoding='utf-8') as f:
        json.dump(config, f, ensure_ascii=False, indent=4)


FontSize = config['font_size']
ListButtonSize = config['list_button_size']
fontname = config['font_name']
Size = tuple(config['size'])
SizeButton = tuple(config['size_button'])
windowPos = tuple(config['window_size'])

try:
    import Adminchecker
except ImportError as e:
    print(f"导入 Adminchecker 失败: {e}")

try:
    import DNSShower
except ImportError as e:
    print(f"导入 DNSShower 失败: {e}")


try:
    import NetworkTraffic
except ImportError as e:
    print(f"导入 NetworkTraffic 失败: {e}")



try:
    import DownloadUI
except ImportError as e:
    print(f"导入 DownloadUI 失败: {e}")

try:
    from TPort import *
except ImportError as e:
    print(f"导入 TPort 失败: {e}")

try:
    import FileShareShell
except ImportError as e:
    print(f"导入 FileShareShell 失败: {e}")

try:
    import LinkButton
except ImportError as e:
    print(f"导入 LinkButton 失败: {e}")

try:
    import BatchDownload
except ImportError as e:
    print(f"导入 BatchDownload 失败: {e}")

try:
    from Ping import *
except ImportError as e:
    print(f"导入 Ping 失败: {e}")

try:
    import Scanner
except ImportError as e:
    print(f"导入 Scanner 失败: {e}")
    Scanner = None

try:
    from update import *
except ImportError as e:
    print(f"导入 update 失败: {e}")

try:
    import options
except ImportError as e:
    print(f"导入 options 失败: {e}")

try:
    import Hotkeys
except ImportError as e:
    print(f"导入 Hotkeys 失败: {e}")

try:
    import FileServer
except ImportError as e:
    print(f"导入 FileServer 失败: {e}")

try:
    import PortManager
except ImportError as e:
    print(f"导入 PortManager 失败: {e}")
#插件
program_dir = os.path.dirname(os.path.abspath(__file__))
plugins_dir = os.path.join(program_dir, "Plugins")

if os.path.exists(plugins_dir) and plugins_dir not in sys.path:
    sys.path.insert(0, plugins_dir)

plugins = {}

try:
    if not os.path.exists(plugins_dir):
        print(f"插件目录 {plugins_dir} 不存在")
        logging.info(f"插件目录 {plugins_dir} 不存在")
    else:
        print(f"正在扫描插件目录: {plugins_dir}")
        logging.info(f"正在扫描插件目录: {plugins_dir}")
        if plugins_dir not in sys.path:
            sys.path.insert(0, plugins_dir)
        
        for filename in os.listdir(plugins_dir):
          
            if (filename == "__init__.py" or 
                filename == "__pycache__" or
                not (filename.endswith('.pyd') or filename.endswith('.py'))):
                continue
                
            plugin_name = os.path.splitext(filename)[0]
            
            if not plugin_name:
                continue
            
            try:
                print(f"正在尝试加载插件: {plugin_name}")
                logging.info(f"正在尝试加载插件: {plugin_name}")
              
                plugin_module = __import__(plugin_name)
                plugins[plugin_name] = plugin_module
                
                globals()[plugin_name] = plugin_module
                print(f"成功加载插件: {plugin_name}")
                logging.info(f"成功加载插件: {plugin_name}")
                
            except Exception as e:
                print(f"无法加载插件 {plugin_name}: {e}")
                logging.warning(f"无法加载插件 {plugin_name}: {e}")
                
except Exception as e:
    print(f"读取插件目录时出错: {e}")
    logging.info(f"读取插件目录时出错: {e}")
finally:
    if plugins_dir in sys.path:
        sys.path.remove(plugins_dir)
#=======================================




username_ctrl,password_ctrl=None,None

check=None

def on_analyze(event):
    global url_text_analyze,time_ctrl,check
    default_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    head = default_ua
    try:
        import SiteHeaders
        head = SiteHeaders.resolve_headers(url_text_analyze.GetValue())
    except Exception:
        pass

    import analyze 
    analyze.on_analyze_button(url_text_analyze.GetValue(), head, int(time_ctrl.GetValue()), check.GetValue())

def on_go_to_file(event):
        

    if os.path.isdir(dirs):
        os.startfile(dirs) 

def on_go_to_advanced(event):
    global listbook
   
    listbook.ChangeSelection(1)
def url3(frame, event):
    pass

def on_download_button(event):
    global url_text_1, filename_text_1, dirs
    url = url_text_1.GetValue()
    filename = filename_text_1.GetValue()
    
  
    history_path = os.path.join(target_folder, "history.json")
    history = []
    if os.path.exists(history_path):
        with open(history_path, 'r', encoding='utf-8') as f:
            history = json.load(f)
    
    history.append({
        "url": url,
        "filename": filename,
        "time": time.strftime("%Y-%m-%d %H:%M:%S")
    })
    
    with open(history_path, 'w', encoding='utf-8') as f:
        json.dump(history, f, ensure_ascii=False, indent=4)
    
    default_ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    he = default_ua
    try:
        import SiteHeaders
        he = SiteHeaders.resolve_headers(url, filename, dirs)
    except Exception:
        pass

    import CommonDownload
    CommonDownload.download_file(url, dirs+filename, he)
    print(f"URL: {url}, 文件名: {filename}")
    logging.debug(f"URL: {url}, 文件名: {filename}")
    frame.SetStatusText("")

def thread_download_button(event):
    global url_text, filename_text, thread_choice, packet_size_choice,dirs
    url = url_text.GetValue()
    filename = filename_text.GetValue()
    
 
    history_path = os.path.join(target_folder, "history.json")
    history = []
    if os.path.exists(history_path):
        with open(history_path, 'r', encoding='utf-8') as f:
            history = json.load(f)
    
    history.append({
        "url": url,
        "filename": filename,
        "time": time.strftime("%Y-%m-%d %H:%M:%S")
    })
    
    with open(history_path, 'w', encoding='utf-8') as f:
        json.dump(history, f, ensure_ascii=False, indent=4)
    
    import DownloadCore
    DownloadCore.download_window(
    url=url,
    filename=filename,
    save_path=dirs,
    disable_ssl = True ,
    thread_count=int(thread_choice.GetValue())
)


def on_download_enter(frame, event):
    pass

def on_help_enter(frame, event):
    pass

def on_url_enter(frame, event):
    pass

def on_url_enter_2(frame, event):
    pass

def on_filename_enter(frame, event):
    pass

def on_leave(frame, event):
    global vision
    

def on_thread_enter(frame, event):
    pass

def on_packet_size_enter(frame, event):
    pass



#======================


def _clipboard_url():
    """读取剪贴板文本；若它看起来像下载链接则返回该链接，否则返回 None。"""
    try:
        cb = wx.Clipboard.Get()
        if cb is None:
            return None
        if not cb.Open():
            return None
        try:
            buf = wx.TextDataObject()
            if cb.GetData(buf):
                txt = buf.GetText().strip()
                if _is_download_url(txt):
                    return txt
        finally:
            cb.Close()
    except Exception:
        pass
    return None


def _is_download_url(text):
    if not text:
        return False
    t = text.strip()
    if len(t) < 8:
        return False
    return t.startswith(('http://', 'https://', 'ftp://', 'ftps://'))


def _clipboard_new_download(frame):
    try:
        prefill_url = _clipboard_url()
        wx.CallAfter(lambda: DownloadUI.trigger_new_download(frame, prefill_url=prefill_url))
    except Exception as e:
        print(f"从剪贴板新建下载错误: {e}")
        logging.error(f"从剪贴板新建下载错误: {e}")


#====================== 全局快捷键 ======================

_hotkeys = None
_hotkey_frame = None


def _ensure_frame_visible(frame):
    if not frame.IsShown():
        frame.Show()
    if frame.IsIconized():
        frame.Iconize(False)
    frame.Raise()


def _hotkey_clipboard_download():
    frame_ = _hotkey_frame
    if frame_ is None:
        return
    prefill_url = _clipboard_url()

    def run():
        _ensure_frame_visible(frame_)
        DownloadUI.trigger_new_download(frame_, prefill_url=prefill_url)
    wx.CallAfter(run)


def _hotkey_new_download():
    frame_ = _hotkey_frame
    if frame_ is None:
        return

    def run():
        _ensure_frame_visible(frame_)
        DownloadUI.trigger_new_download(frame_)
    wx.CallAfter(run)


def _hotkey_toggle_window():
    frame_ = _hotkey_frame
    if frame_ is None:
        return

    def toggle():
        if frame_.IsShown() and not frame_.IsIconized():
            frame_.Hide()
            return
        _ensure_frame_visible(frame_)
    wx.CallAfter(toggle)


def _hotkey_traffic_mini():
    frame_ = _hotkey_frame

    def run():
        try:
            import NetworkTraffic
            NetworkTraffic.show_mini_window(frame_)
        except Exception as e:
            logging.error(f"显示流量转盘小窗失败: {e}")
    wx.CallAfter(run)


_HOTKEY_HANDLERS = {
    "hotkey_new_download": _hotkey_new_download,
    "hotkey_clipboard_download": _hotkey_clipboard_download,
    "hotkey_toggle_window": _hotkey_toggle_window,
    "hotkey_traffic_mini": _hotkey_traffic_mini,
}


def reload_hotkeys():
    if _hotkeys is None or not _hotkeys.supported():
        return
    try:
        _hotkeys.register(Hotkeys.load_bindings())
    except Exception as e:
        logging.error(f"注册全局快捷键失败: {e}")


def hotkey_errors():
    if _hotkeys is None:
        return []
    return _hotkeys.errors()


def _startup_aria2_and_ready():
    def get_ctl():
        return globals().get('status_ctl')

    enabled = False
    try:
        import TorrentDownload as TD
        enabled = TD.aria2_enabled()
    except Exception as e:
        logging.error(f"aria2 状态读取失败: {e}")

    if not enabled:
        c = get_ctl()
        if c:
            wx.CallAfter(c.set_state, "aria2 已禁用")
            wx.CallAfter(c.ready)
        return

    c = get_ctl()
    if c:
        c.set_state("正在启动 aria2 服务...")

    def work():
        ok, err = False, None
        try:
            import TorrentDownload as TD
            exe = TD.find_aria2c()
            if not exe:
                err = "未找到 aria2 引擎"
            else:
                cfg = TD.read_config()
                port = int(cfg.get("aria2_rpc_port", 6800) or 6800)
                secret = cfg.get("aria2_rpc_secret", "") or None
                opts = cfg.get("aria2_options") or {}
                svc = TD.get_service(exe=exe, port=port, secret=secret, options=opts)
                if svc is None:
                    err = "aria2 服务不可用"
                else:
                    ok, err = svc.start()
        except Exception as e:
            err = str(e)
        cc = get_ctl()
        if cc:
            def done():
                cc.set_state("aria2 服务已就绪" if ok else
                             ("aria2 服务启动失败" + ((": " + str(err)) if err else "")))
                cc.ready()
            wx.CallAfter(done)

    threading.Thread(target=work, daemon=True).start()


def _set_btn_icon(btn, icon_name, size=20):
   
    try:
        path = os.path.join("icons", icon_name)
        if not os.path.isfile(path):
            return btn
        img = wx.Image(path, wx.BITMAP_TYPE_PNG)
        if not img.IsOk():
            return btn
        img = img.Scale(size, size, wx.IMAGE_QUALITY_HIGH)
        btn.SetBitmap(wx.Bitmap(img))
        btn.SetBitmapMargins(6, 0)
    except Exception:
        pass
    return btn


def _add_press_feedback(btn):

    try:
        base = btn.GetBackgroundColour()
    except Exception:
        return btn

    def _shade(colour, factor):
        return wx.Colour(max(0, min(255, int(colour.Red() * factor))),
                         max(0, min(255, int(colour.Green() * factor))),
                         max(0, min(255, int(colour.Blue() * factor))))

    def on_down(event):
        btn.SetBackgroundColour(_shade(base, 0.85))
        btn.Refresh()
        event.Skip()

    def on_up(event):
        btn.SetBackgroundColour(base)
        btn.Refresh()
        event.Skip()

    btn.Bind(wx.EVT_LEFT_DOWN, on_down)
    btn.Bind(wx.EVT_LEFT_UP, on_up)
    btn.Bind(wx.EVT_LEAVE_WINDOW, on_up)
    return btn



_TRACKED_LIBS = [
    ("wx", "wxPython"),
    ("requests", "requests"),
    ("urllib3", "urllib3"),
    ("bs4", "beautifulsoup4"),
    ("selenium", "selenium"),
    ("playwright", "playwright"),
    ("PIL", "Pillow"),
    ("dns", "dnspython"),
    ("psutil", "psutil"),
    ("Notifier", None),
    ("gi", "PyGObject"),
    ("lxml", "lxml"),
]


def _aria2c_present():
    """检测程序内是否携带 aria2c(优先 bin/，兼容旧版根目录)。"""
    names = ("aria2c.exe", "aria2c") if platform.system() == "Windows" else ("aria2c", "aria2c.exe")
    for base in (os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "bin"),
                 os.path.dirname(os.path.abspath(sys.argv[0]))):
        if any(os.path.exists(os.path.join(base, n)) for n in names):
            return True
    return False


# 扫描自身源码时跳过的目录
_USED_SCAN_SKIP_DIRS = {"venv", "venv311", ".git", "__pycache__",
                        "NodaniumLauncher.dist", "bin", "node_modules", "docs"}


def _scan_used_modules():
    """静态扫描程序自身源码，返回实际 import 的顶层模块集合。"""
    import ast
    root_dir = os.path.dirname(os.path.abspath(__file__))
    tops = set()
    for root, dirs, files in os.walk(root_dir):
        dirs[:] = [d for d in dirs if d not in _USED_SCAN_SKIP_DIRS]
        for fn in files:
            if not fn.endswith(".py"):
                continue
            try:
                with open(os.path.join(root, fn), encoding="utf-8", errors="ignore") as fh:
                    tree = ast.parse(fh.read())
            except Exception:
                continue
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    for a in node.names:
                        tops.add(a.name.split(".")[0])
                elif isinstance(node, ast.ImportFrom):
                    if node.level == 0 and node.module:
                        tops.add(node.module.split(".")[0])
    return tops


def _classify_used_modules():
    """把程序实际使用的模块分为 (标准库, 第三方库) 两个排序列表。"""
    tops = _scan_used_modules()
    std_names = getattr(sys, "stdlib_module_names", None) or set()
    root_dir = os.path.dirname(os.path.abspath(__file__))
    local = {os.path.splitext(f)[0] for f in os.listdir(root_dir) if f.endswith(".py")}
    std = sorted(n for n in tops if n in std_names)
    third = sorted(n for n in tops if n not in std_names and n not in local
                   and not n.startswith("_"))
    return std, third


def _used_modules_text():
    """把程序实际使用的库整理为分组文本，用于复制/展示。"""
    std, third = _classify_used_modules()
    lines = ["=== 使用的库 ===", f"标准库 ({len(std)}): " + "  ".join(std), "",
             f"第三方库 ({len(third)}): " + "  ".join(third)]
    return "\n".join(lines)


def _get_pkg_version(name):
    """优先用 importlib.metadata 获取已安装包版本，失败再回退到模块 __version__。"""
    try:
        from importlib.metadata import version as _pkg_version, PackageNotFoundError
        try:
            return _pkg_version(name)
        except PackageNotFoundError:
            pass
    except Exception:
        pass
    try:
        mod = __import__(name)
        for attr in ("__version__", "version", "VERSION"):
            v = getattr(mod, attr, None)
            if isinstance(v, str):
                return v
    except Exception:
        pass
    return None


def _collect_library_info():
    """收集软件运行环境与所有关键库的版本信息，返回格式化文本。"""
    lines = []
    lines.append("=== 运行环境 ===")
    lines.append(f"程序版本    : {vision}")
    lines.append(f"Python      : {sys.version.split()[0]}")
    lines.append(f"Python路径  : {sys.executable}")
    lines.append(f"操作系统    : {platform.system()} {platform.release()} ({platform.version()})")
    lines.append(f"架构        : {platform.machine()}")
    lines.append(f"处理器      : {platform.processor() or '未知'}")
    lines.append(f"字节序      : {sys.byteorder}")
    lines.append(f"数据目录    : {target_folder}")
    lines.append(f"下载目录    : {dirs}")
    lines.append("")
    lines.append("=== 依赖库 ===")
    for mod_name, disp_name in _TRACKED_LIBS:
        ver = _get_pkg_version(mod_name)
        lines.append(f"{disp_name:<14}: {ver if ver else '未安装'}")

    try:
        lines.append("")
        lines.append("=== 内置组件 ===")
        lines.append(f"aria2c      : {'存在' if _aria2c_present() else '未找到'}")
        lines.append(f"wxWidgets   : {wx.version()}")
        lines.append(f"GTK版本     : {wx.PlatformInfo}")
    except Exception as e:
        lines.append(f"(内置组件信息获取失败: {e})")

    lines.append("")
    lines.append(_used_modules_text())
    return "\n".join(lines)


def _collect_runtime_info():
    """收集运行环境信息，返回 (标签, 值) 列表。"""
    rows = [
        ("程序版本", vision),
        ("Python", sys.version.split()[0]),
        ("操作系统", f"{platform.system()} {platform.release()}"),
        ("架构", platform.machine()),
        ("数据目录", target_folder),
        ("下载目录", dirs),
    ]
    return rows


def show_library_info_dialog(parent):
    """关于页「详细信息」按钮：弹出居中排版的鸣谢式版本信息窗口。"""
    dlg = wx.Dialog(parent, title="详细信息", size=(640, 560),
                    style=wx.DEFAULT_DIALOG_STYLE | wx.RESIZE_BORDER)
    dlg.SetBackgroundColour(wx.Colour(250, 250, 252))

    outer = wx.BoxSizer(wx.VERTICAL)

    scroll = wx.ScrolledWindow(dlg, style=wx.VSCROLL)
    scroll.SetScrollRate(0, 15)
    scroll.SetBackgroundColour(wx.Colour(250, 250, 252))

    def _clamp_scroll(evt=None):
        try:
            best = scroll.GetBestVirtualSize()
            cw, ch = scroll.GetClientSize()
            scroll.SetVirtualSize((max(best.width, cw), max(best.height, ch)))
        except Exception:
            pass
        if evt is not None:
            evt.Skip()

    scroll.Bind(wx.EVT_SIZE, _clamp_scroll)

    body = wx.BoxSizer(wx.VERTICAL)
    body.AddSpacer(24)

    def add_centered_label(text, size_delta=0, bold=False, colour=(60, 60, 60), gap=4, wrap=0):
        lbl = wx.StaticText(scroll, label=text)
        lbl.SetForegroundColour(wx.Colour(*colour))
        lbl.SetFont(wx.Font(FontSize + size_delta, wx.FONTFAMILY_DEFAULT,
                            wx.FONTSTYLE_NORMAL,
                            wx.FONTWEIGHT_BOLD if bold else wx.FONTWEIGHT_NORMAL,
                            faceName=fontname))
        if wrap:
            lbl.Wrap(wrap)
        body.Add(lbl, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP | wx.LEFT | wx.RIGHT, gap)
        return lbl

    def add_section_title(text, gap=18):
        lbl = wx.StaticText(scroll, label=text)
        lbl.SetForegroundColour(wx.Colour(150, 150, 155))
        lbl.SetFont(wx.Font(FontSize - 5, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL,
                            wx.FONTWEIGHT_BOLD, faceName=fontname))
        body.Add(lbl, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP, gap)
        line = wx.StaticLine(scroll, size=(360, 1))
        body.Add(line, 0, wx.ALIGN_CENTER_HORIZONTAL | wx.TOP | wx.BOTTOM, 6)

    # 顶部标题
    add_centered_label("Nodanium", 8, bold=True, colour=(40, 40, 40), gap=0)
    add_centered_label(f"版本 {vision}", -2, colour=(130, 130, 130), gap=4)

    # 运行环境
    add_section_title("运 行 环 境", gap=26)
    for label, value in _collect_runtime_info():
        add_centered_label(f"{label}  {value}", -4, colour=(90, 90, 90), gap=3)

    # 依赖库
    add_section_title("依 赖 库")
    for mod_name, disp_name in _TRACKED_LIBS:
        ver = _get_pkg_version(mod_name)
        color = (90, 90, 90) if ver else (190, 150, 150)
        add_centered_label(f"{disp_name}  {ver if ver else '未安装'}", -4,
                           colour=color, gap=3)

    # 内置组件
    add_section_title("内 置 组 件")
    try:
        has_aria = _aria2c_present()
        add_centered_label(f"aria2c  {'存在' if has_aria else '未找到'}", -4,
                           colour=(90, 90, 90), gap=3)
        add_centered_label(f"wxWidgets  {wx.version()}", -4, colour=(90, 90, 90), gap=3)
    except Exception:
        pass

    # 使用的库（程序实际 import 的标准库 + 第三方库）
    add_section_title("使 用 的 库")
    try:
        std, third = _classify_used_modules()
        add_centered_label(f"标准库  {len(std)} 个", -4, bold=True,
                           colour=(80, 80, 80), gap=6)
        add_centered_label("  ".join(std) if std else "无", -6,
                           colour=(110, 110, 110), gap=3, wrap=560)
        add_centered_label(f"第三方库  {len(third)} 个", -4, bold=True,
                           colour=(80, 80, 80), gap=8)
        add_centered_label("  ".join(third) if third else "无", -6,
                           colour=(110, 110, 110), gap=3, wrap=560)
    except Exception as e:
        add_centered_label(f"(使用的库信息获取失败: {e})", -4,
                           colour=(190, 150, 150), gap=3)

    body.AddSpacer(28)
    scroll.SetSizer(body)
    scroll.FitInside()
    _clamp_scroll()
    outer.Add(scroll, 1, wx.EXPAND | wx.ALL, 6)

    # 底部按钮
    btn_sizer = wx.BoxSizer(wx.HORIZONTAL)
    copy_btn = wx.Button(dlg, label="复制信息")
    close_btn = wx.Button(dlg, wx.ID_CANCEL, label="关闭")

    def on_copy(event):
        info = _collect_library_info()
        if wx.TheClipboard.Open():
            wx.TheClipboard.SetData(wx.TextDataObject(info))
            wx.TheClipboard.Close()
            wx.MessageBox("版本信息已复制到剪贴板", "提示",
                          wx.OK | wx.ICON_INFORMATION, dlg)

    copy_btn.Bind(wx.EVT_BUTTON, on_copy)
    close_btn.Bind(wx.EVT_BUTTON, lambda e: dlg.EndModal(wx.ID_CANCEL))
    btn_sizer.AddStretchSpacer(1)
    btn_sizer.Add(copy_btn, 0, wx.ALL, 6)
    btn_sizer.Add(close_btn, 0, wx.ALL, 6)
    outer.Add(btn_sizer, 0, wx.EXPAND | wx.LEFT | wx.RIGHT | wx.BOTTOM, 10)

    dlg.SetSizer(outer)
    dlg.CentreOnParent()
    dlg.ShowModal()
    dlg.Destroy()


def create_tray_icon(frame):
    tray = None
    try:
        print("正在创建托盘图标...")
        logging.info("正在创建托盘图标...")
 
        icon_path = 'icons/Admin_icon.png' if Adminchecker.is_admin() else 'icons/Nodanium.png'
        if not os.path.exists(icon_path):
            print(f"错误：图标文件不存在: {icon_path}")
            logging.error(f"错误：图标文件不存在: {icon_path}")
            return None
        
        if Adminchecker.is_admin():
            icon = wx.Icon('icons/Admin_icon.png', wx.BITMAP_TYPE_PNG)
            print("管理员图标加载成功")
            tray = wx.adv.TaskBarIcon()
            print("TaskBarIcon 创建成功")
            tray.SetIcon(icon, "Nodanium(管理员)")
            print("托盘图标设置成功")
        else:
            icon = wx.Icon('icons/Nodanium.png', wx.BITMAP_TYPE_PNG)
            print("普通图标加载成功")
            tray = wx.adv.TaskBarIcon()
            print("TaskBarIcon 创建成功")
            tray.SetIcon(icon, "Nodanium(钒合金)")
            print("托盘图标设置成功")
            
    except Exception as e:
        print(f"创建托盘图标失败: {e}")
        import traceback
        traceback.print_exc()
        logging.error(f"创建托盘图标失败: {e}")
        return None
    status_bar = frame.CreateStatusBar(3)
    status_bar.SetStatusWidths([-1, -2, -1])
    status_bar.SetStatusText("Nodanium", 1)
    status_bar.SetStatusText(f"版本: {vision}", 2)


    _IDLE_BG = wx.Colour(240, 240, 240)
    _READY_BG = wx.Colour(60, 200, 90)

    def _lerp(c1, c2, t):
        return wx.Colour(int(c1.Red() + (c2.Red() - c1.Red()) * t),
                         int(c1.Green() + (c2.Green() - c1.Green()) * t),
                         int(c1.Blue() + (c2.Blue() - c1.Blue()) * t))

    class _StatusBarCtl(object):
       

        def __init__(self, bar):
            self.bar = bar
            self.timer = wx.Timer(bar)
            self.bar.Bind(wx.EVT_TIMER, self._on_tick, self.timer)
            self._step = 0
            self._total = 12          # 12 步 × 50ms ≈ 0.6s：一半渐入绿、一半渐出白
            self._msg = ""
            self.set_state("正在初始化...")

        def set_state(self, text):
            
            self._msg = text
            try:
                self.bar.SetStatusText(text, 0)
            except Exception:
                pass

        def ready(self):
       
            self._step = 0
            self.set_state("就绪")
            self.timer.Start(50)
            self._on_tick(None)

        def _apply(self, t):
       
            try:
                self.bar.SetBackgroundColour(_lerp(_IDLE_BG, _READY_BG, t))
                self.bar.SetForegroundColour(_lerp(wx.Colour(120, 120, 120),
                                                   wx.Colour(20, 110, 45), t))
                self.bar.Refresh()
            except Exception:
                pass

        def _on_tick(self, evt):
            self._step += 1
            half = self._total / 2.0
            if self._step <= half:
                t = self._step / half                     
            else:
                t = max(0.0, 1.0 - (self._step - half) / half) 
            self._apply(t)
            if self._step >= self._total:
                self.timer.Stop()
                self._apply(0.0)

    status_ctl = _StatusBarCtl(status_bar)
    try:
        frame._status_ctl = status_ctl
    except Exception:
        pass
    globals()['status_ctl'] = status_ctl


    def create_menu():
        menu = wx.Menu()
        
 
        show_item = menu.Append(wx.ID_ANY, "显示窗口")
        hid_item = menu.Append(wx.ID_ANY, "隐藏窗口")
        menu.AppendSeparator()  
        dwn_item = menu.Append(wx.ID_ANY, "从剪贴板新建下载")
        menu.AppendSeparator()  
        update_item = menu.Append(wx.ID_ANY, "检测更新")
        opt_item = menu.Append(wx.ID_ANY, "首选项")
        menu.AppendSeparator()  
        exit_item = menu.Append(wx.ID_EXIT, "退出")
        
        
        def on_show(event):
            frame.Show()
            frame.Raise()
            frame.Iconize(False)
            
        def on_exit(event):
            _exit_program()
            
        def on_hid(event):
            frame.Hide()
            
        def on_check(event):
            wx.CallAfter(show_update_dialog, "V"+vision)
            
        def opt_check(event):
            options.options(event)
            
        def on_clip_download(event):
            _clipboard_new_download(frame)
            
        tray.Bind(wx.EVT_MENU, on_show, show_item)
        tray.Bind(wx.EVT_MENU, on_exit, exit_item)
        tray.Bind(wx.EVT_MENU, on_hid, hid_item)
        tray.Bind(wx.EVT_MENU, on_clip_download, dwn_item)
        tray.Bind(wx.EVT_MENU, on_check, update_item)
        tray.Bind(wx.EVT_MENU, opt_check, opt_item)
        
        return menu

    def on_tray_double_click(event):
        frame.Show()
        frame.Raise()
        frame.Iconize(False)
        
    tray.Bind(wx.adv.EVT_TASKBAR_LEFT_DCLICK, on_tray_double_click)
    
 
    def on_right_click(event):
      
        try:
            menu = create_menu()
     
            tray.PopupMenu(menu)
            menu.Destroy()
        except Exception as e:
            print(f"托盘菜单错误: {e}")
            logging.error(f"托盘菜单错误: {e}")
    
    tray.Bind(wx.adv.EVT_TASKBAR_RIGHT_DOWN, on_right_click)



    return tray  
def _exit_program():
    logging.info('程序退出')
    import Shutdown
    Shutdown.request_exit(frame)

def Window(silence=False):
    global url_text_1, filename_text_1,check
    global url_text, filename_text, thread_choice, packet_size_choice, download_button_2
    global listbook
    global url_text_analyze
    global listbook, panel5 
    global username_ctrl,password_ctrl
    global time_ctrl
    app = wx.App()
    

    if config.get("high_dpi") == True and sys_type == "Windows":
        logging.info('高DPI模式已启用')
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)  # 高DPI！！！！！！太不容易了!!!!
        except Exception as e:
            logging.warning(f"高DPI设置失败: {str(e)}")
    il = wx.ImageList(32, 32)
    _icon_cache = {}

    def _nav_bitmap(path):
        bmp = wx.Bitmap(path)
        if bmp.IsOk() and (bmp.GetWidth() != 32 or bmp.GetHeight() != 32):
            bmp = wx.Bitmap(wx.Image(path, wx.BITMAP_TYPE_PNG).Scale(32, 32, wx.IMAGE_QUALITY_HIGH))
        return bmp

    def _icon_id(path):
        if path not in _icon_cache:
            _icon_cache[path] = il.Add(_nav_bitmap(path))
        return _icon_cache[path]

    icon = wx.Icon('icons/home.png', wx.BITMAP_TYPE_PNG)

    global frame 
    if Adminchecker.is_admin(): 
        frame = wx.Frame(None, title="Nodanium(管理员)", size=windowPos) 
    else:
        frame = wx.Frame(None, title="Nodanium", size=windowPos)
    
    frame.timer = wx.Timer(frame)

    def on_close(event):
        frame.Hide()
        
    frame.Bind(wx.EVT_CLOSE, on_close)

    frame.SetBackgroundColour(wx.Colour(200, 200, 200))
    listbook = wx.Treebook(frame, style=wx.TB_LEFT)
    listbook.SetBackgroundColour(wx.Colour(200, 200, 200))
    listbook.AssignImageList(il)
    listbook.SetFont(wx.Font(ListButtonSize, wx.FONTFAMILY_DEFAULT, 
                  wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, 
                  faceName=fontname))

    _frame_sizer = wx.BoxSizer(wx.VERTICAL)
    _frame_sizer.Add(listbook, 1, wx.EXPAND)
    frame.SetSizer(_frame_sizer)
    frame.Layout()

    
    _nav_tree = listbook.GetTreeCtrl()
    def _on_tree_sel_changing(event):
        try:
            item = event.GetItem()
            if item.IsOk() and _nav_tree.ItemHasChildren(item):
                
                event.Veto()
                if _nav_tree.IsExpanded(item):
                    _nav_tree.Collapse(item)
                else:
                    _nav_tree.Expand(item)
                return
        except Exception as e:
            logging.error(f"父节点点击处理失败: {e}")
        event.Skip()
    _nav_tree.Bind(wx.EVT_TREE_SEL_CHANGING, _on_tree_sel_changing)


    _sidebar_state = {'active': False, 'width': 160}
    SIDEBAR_MIN = 90
    SIDEBAR_MAX = 380
    _cursor_resize = wx.Cursor(wx.CURSOR_SIZEWE)

    _resize_bar = wx.Panel(listbook)
    _resize_bar.SetBackgroundColour(wx.Colour(170, 170, 170))
    _resize_bar.SetCursor(_cursor_resize)

    def _apply_saved_width():
        saved_w = int(config.get('sidebar_width', 160) or 160)
        if saved_w >= SIDEBAR_MIN:
            _nav_tree.SetMinSize((saved_w, -1))
            _sidebar_state['width'] = saved_w
            listbook.SendSizeEvent()

    def _position_resize_bar():
        try:
            w = _nav_tree.GetSize().width
            h = listbook.GetClientSize().height
  
            if w < 0 or h < 1:
                return
            _resize_bar.SetPosition((w, 0))
            _resize_bar.SetSize((8, h))
            _resize_bar.Raise()
        except Exception:
            pass

    def _on_bar_left_down(event):
        _sidebar_state['active'] = True
        try:
            _resize_bar.CaptureMouse()
        except Exception:
            pass
        event.Skip()

    def _on_bar_motion(event):
        if not _sidebar_state['active']:
            event.Skip()
            return
        try:
            mx = _resize_bar.ScreenToClient(wx.GetMousePosition()).x
            bar_x = _resize_bar.GetPosition().x
            new_w = max(SIDEBAR_MIN, min(SIDEBAR_MAX, bar_x + mx))
            _nav_tree.SetMinSize((new_w, -1))
            _sidebar_state['width'] = new_w
            _position_resize_bar()
            listbook.SendSizeEvent()
        except Exception as e:
            logging.error(f"调整左树宽度失败: {e}")
        event.Skip()

    def _on_bar_left_up(event):
        if _sidebar_state['active']:
            _sidebar_state['active'] = False
            try:
                if _resize_bar.HasCapture():
                    _resize_bar.ReleaseMouse()
            except Exception:
                pass
           
            try:
                new_w = _sidebar_state.get('width', _nav_tree.GetSize().width)
                if new_w >= SIDEBAR_MIN:
           
                    try:
                        with open(config_path, 'r', encoding='utf-8') as f:
                            fresh = json.load(f)
                        if not isinstance(fresh, dict):
                            fresh = dict(config)
                    except Exception:
                        fresh = dict(config)
                    fresh['sidebar_width'] = new_w
                    config['sidebar_width'] = new_w
                    with open(config_path, 'w', encoding='utf-8') as f:
                        json.dump(fresh, f, ensure_ascii=False, indent=4)
            except Exception as e:
                logging.error(f"保存左树宽度失败: {e}")
            event.Skip()

    _resize_bar.Bind(wx.EVT_LEFT_DOWN, _on_bar_left_down)
    _resize_bar.Bind(wx.EVT_MOTION, _on_bar_motion)
    _resize_bar.Bind(wx.EVT_LEFT_UP, _on_bar_left_up)
    listbook.Bind(wx.EVT_SIZE, lambda evt: (_position_resize_bar(), evt.Skip()))
    _nav_tree.Bind(wx.EVT_SIZE, lambda evt: (_position_resize_bar(), evt.Skip()))
    frame.Bind(wx.EVT_SIZE, lambda evt: (_position_resize_bar(), evt.Skip()))

    _apply_saved_width()
    _position_resize_bar()


    panel0 = wx.Panel(listbook)

    panel13 = wx.Panel(listbook)
 
    panel3 = wx.Panel(listbook)
    panel4 = wx.Panel(listbook)
    panel5 = wx.Panel(listbook)
    panel6 = wx.Panel(listbook)
    panel7 = wx.Panel(listbook)
   
    panel9 = wx.Panel(listbook)
    panel10 = wx.Panel(listbook)
    panel11 = wx.Panel(listbook)
    panel12 = wx.Panel(listbook)
    panel14 = wx.Panel(listbook)
    panel15 = wx.Panel(listbook)
    panel18 = wx.Panel(listbook)
    if Scanner is not None:
        panel16, panel17, panel19 = Scanner.create_containers(listbook)
    else:
        panel16 = wx.Panel(listbook)
        panel17 = wx.Panel(listbook)
        panel19 = wx.Panel(listbook)
    panel0.SetBackgroundColour(wx.Colour(255, 255, 255))


    panel3.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel4.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel5.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel6.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel7.SetBackgroundColour(wx.Colour(255, 255, 255))
   
    panel9.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel10.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel11.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel12.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel13.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel14.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel15.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel16.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel17.SetBackgroundColour(wx.Colour(255, 255, 255))
    panel19.SetBackgroundColour(wx.Colour(255, 255, 255))


    listbook.AddPage(panel0, "主页", imageId=_icon_id('icons/home.png'))

    listbook.AddPage(panel13, "下载管理", imageId=_icon_id('icons/download.png'))
    

    # 网络工具
    listbook.AddPage(wx.Panel(listbook), "网络工具", imageId=_icon_id('icons/tool.png'))
    listbook.AddSubPage(panel3, "网页筛选", imageId=_icon_id('icons/analyse.png')) 
    listbook.AddSubPage(panel9, "DNS编辑", imageId=_icon_id('icons/DNS.png'))  
    listbook.AddSubPage(panel10, "Ping", imageId=_icon_id('icons/ping.png')) 
    
    
    
    listbook.AddSubPage(panel11, "文件服务", imageId=_icon_id('icons/filesever.png'))
    listbook.AddSubPage(panel6, "转发文件", imageId=_icon_id('icons/path_to_icon6.png'))  
    listbook.AddSubPage(panel14, "流量转盘", imageId=_icon_id('icons/traffic.png'))  
    listbook.AddPage(panel18, "扫描", imageId=_icon_id('icons/scan.png'))
    if Scanner is not None:
        try:
            listbook.AddSubPage(panel16, "主机发现", imageId=_icon_id('icons/scan_host.png'))
            listbook.AddSubPage(panel17, "端口扫描", imageId=_icon_id('icons/scan_port.png'))
            listbook.AddSubPage(panel19, "WiFi扫描", imageId=_icon_id('icons/scan_wifi.png'))
        except Exception as e:
            print(f"扫描面板加载失败: {e}")
            logging.error(f"扫描面板加载失败: {e}")
    # 管理功能
    listbook.AddPage(wx.Panel(listbook), "管理功能", imageId=_icon_id('icons/manage.png'))
    listbook.AddSubPage(panel12, "端口管理器", imageId=_icon_id('icons/path_to_icon11.png')) 
    listbook.AddSubPage(panel13, "下载管理", imageId=_icon_id('icons/download.png'))  
    listbook.AddSubPage(panel15, "BT 下载", imageId=_icon_id('icons/download2.png'))
    
    
    try:
        FileShareShell.MainPanel(panel6)
    except Exception as e:
        print(f"文件转发面板加载失败: {e}")
        logging.error(f"文件转发面板加载失败: {e}")
    fileshare_panel = FileServer.FileSharePanel(panel11)  

    PortManager.port_manager_panel(panel12)
    DownloadUI.create_download_panel(panel13)
    try:
        import Aria2Panel
        Aria2Panel.create_aria2_panel(panel15, frame)
    except Exception as e:
        print(f"aria2 管理面板加载失败: {e}")
        logging.error(f"aria2 管理面板加载失败: {e}")
    sizer = wx.BoxSizer(wx.VERTICAL)
    sizer.Add(fileshare_panel, 1, wx.EXPAND|wx.ALL, 5)
    panel11.SetSizer(sizer)
    panel11.Layout()


    #插件加载
    if plugins:
        listbook.AddPage(wx.Panel(listbook), "插件", imageId=_icon_id('icons/Plugin.png'))
        try:
            if "ChatPort" in plugins:
                listbook.AddSubPage(panel7, "内网通讯", imageId=_icon_id('icons/path_to_icon7.png'))
                ChatPort.init_chat_ui(panel7,frame)

        except Exception as e:
            print(f"没有找到插件: {e}")
            logging.info(f'没有找到插件: {e}')
        try:
   
            for plugin_name, plugin_module in plugins.items():
                if plugin_name == "ChatPort":
                    continue 
                    
                try:
                   
                    plugin_panel = wx.Panel(listbook)
                    plugin_panel.SetBackgroundColour(wx.Colour(255, 255, 255))
                   
                    icon_path = os.path.join("Plugins", f"{plugin_name}.png")
                    
                    
                    if os.path.exists(icon_path):
                        try:
                            img_id = _icon_id(icon_path)
                            logging.info(f'为 {plugin_name} 插件加载了自定义图标')
                        except Exception as e:
                            logging.warning(f'加载 {plugin_name} 插件图标失败: {e}')
                            print(f"加载 {plugin_name} 插件图标失败: {e}")
                            img_id = _icon_id('icons/Plugin.png')
                    else:
                        img_id = _icon_id('icons/Plugin.png')
                    
                    # 创建页面
                    listbook.AddSubPage(plugin_panel, plugin_name, imageId=img_id)
                    
                    
                    if hasattr(plugin_module, 'MainPanel'):
                        plugin_module.MainPanel(plugin_panel)
                        
                        logging.info(f'成功初始化 {plugin_name} 插件界面')
                    else:
                        print(f" {plugin_name} 插件没有 MainPanel 方法")
                        logging.info(f' {plugin_name} 插件没有 MainPanel 方法')
                    if hasattr(plugin_module, 'Run'):
                        plugin_module.Run()
                      
                        logging.info(f'{plugin_name} 插件成功执行Run方法')
                    else:
                       
                        logging.info(f' {plugin_name} 插件没有 Run 方法')
                except Exception as e:
                    print(f"初始化 {plugin_name} 插件界面时出错: {e}")
                    logging.error(f'初始化 {plugin_name} 插件界面时出错: {e}')
        except Exception as e:
            print(f"遍历插件时出错: {e}")
            logging.error(f"遍历插件时出错: {e}")
    DNSShower.init_dns_tab(panel9)

    PingPanel(panel10)
    NetworkTraffic.create_panel(panel14)
    if Scanner is not None:
        try:
            host_panel, port_panel, wifi_panel = Scanner.build_panels(panel16, panel17, panel19)
            host_panel.bind_book(listbook, "扫描")
        except Exception as e:
            print(f"扫描面板初始化失败: {e}")
            logging.error(f"扫描面板初始化失败: {e}")
    

    logging.info('插件已完成加载')


    try:
        import CrawlPanel
        crawl_panel = wx.Panel(listbook)
        crawl_panel.SetBackgroundColour(wx.Colour(255, 255, 255))
        listbook.AddPage(crawl_panel, "爬虫", imageId=_icon_id('icons/analyse.png'))
        crawl_ui = CrawlPanel.create_crawl_panel(crawl_panel, frame)
        _cs = wx.BoxSizer(wx.VERTICAL)
        _cs.Add(crawl_ui, 1, wx.EXPAND)
        crawl_panel.SetSizer(_cs)
        crawl_panel.Layout()
    except Exception as e:
        print(f"爬虫面板加载失败: {e}")
        logging.error(f"爬虫面板加载失败: {e}")

    listbook.AddPage(panel4, "关于...", imageId=_icon_id('icons/path_to_icon4.png'))

    panel3_sizer = wx.BoxSizer(wx.VERTICAL)

 
    title_label = wx.StaticText(panel3, label="从链接中筛选")
    title_label.SetFont(wx.Font(FontSize + 7, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
    panel3_sizer.Add(title_label, 0, wx.ALL | wx.EXPAND, 10)

    hbox_url = wx.BoxSizer(wx.HORIZONTAL)
    url_label_analyze = wx.StaticText(panel3, label="URL:")
    url_label_analyze.SetFont(wx.Font(FontSize, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
    url_text_analyze = wx.TextCtrl(panel3, size=Size)
    url_text_analyze.Bind(wx.EVT_ENTER_WINDOW, lambda event: url3(frame, event))
    url_text_analyze.Bind(wx.EVT_LEAVE_WINDOW, lambda event: on_leave(frame, event))
    hbox_url.Add(url_label_analyze, 0, wx.ALL | wx.CENTER, 5)
    hbox_url.Add(url_text_analyze, 1, wx.ALL | wx.EXPAND, 5)
    panel3_sizer.Add(hbox_url, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

    hbox_timeout = wx.BoxSizer(wx.HORIZONTAL)
    time_ctrl = wx.SpinCtrl(panel3, value="5", min=1, max=120, size=(100, 28))
    hbox_timeout.Add(wx.StaticText(panel3, label="超时时间 (秒):"), 0, wx.ALL | wx.CENTER, 5)
    hbox_timeout.Add(time_ctrl, 0, wx.ALL | wx.CENTER, 5)
    panel3_sizer.Add(hbox_timeout, 0, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)

    check = wx.CheckBox(panel3, label="渲染源码（更慢）")
    panel3_sizer.Add(check, 0, wx.ALL | wx.EXPAND, 10)

    analyze_button = wx.Button(panel3, label="分析", size=SizeButton)
    analyze_button.SetFont(wx.Font(FontSize - 4, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
    analyze_button.Bind(wx.EVT_ENTER_WINDOW, lambda event: frame.SetStatusText)
    analyze_button.Bind(wx.EVT_BUTTON, on_analyze)

    panel3_sizer.Add(analyze_button, 0, wx.ALL | wx.ALIGN_LEFT, 10)

    
    panel3.SetSizer(panel3_sizer)
    panel4_sizer = wx.BoxSizer(wx.VERTICAL)
    panel4_sizer.AddStretchSpacer(1)

    icon_bitmap = None
    if os.path.exists("icons/Nodanium.png"):
        icon_image = wx.Image("icons/Nodanium.png", wx.BITMAP_TYPE_PNG)
        icon_bitmap = wx.StaticBitmap(panel4, -1, wx.Bitmap(icon_image.Scale(72, 72, wx.IMAGE_QUALITY_HIGH)))
        panel4_sizer.Add(icon_bitmap, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 5)

    about_title = wx.StaticText(panel4, label="Nodanium")
    about_title.SetFont(wx.Font(FontSize + 2, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD, faceName=fontname))
    panel4_sizer.Add(about_title, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 3)

    version_label = wx.StaticText(panel4, label=f"版本 {vision}")
    version_label.SetForegroundColour(wx.Colour(120, 120, 120))
    version_label.SetFont(wx.Font(FontSize - 2, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
    panel4_sizer.Add(version_label, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 3)

    separator = wx.StaticLine(panel4, style=wx.LI_HORIZONTAL)
    panel4_sizer.Add(separator, 0, wx.LEFT | wx.RIGHT | wx.ALIGN_CENTER_HORIZONTAL, 1)

    info_sizer = wx.GridBagSizer(hgap=10, vgap=4)

    def make_info_label(parent, text):
        lbl = wx.StaticText(parent, label=text)
        lbl.SetForegroundColour(wx.Colour(100, 100, 100))
        lbl.SetFont(wx.Font(FontSize - 4, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
        return lbl

    def make_info_value(parent, text):
        lbl = wx.StaticText(parent, label=text)
        lbl.SetForegroundColour(wx.Colour(40, 40, 40))
        lbl.SetFont(wx.Font(FontSize - 4, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname))
        return lbl

    info_rows = [
        ("作者", "YJY-yc"),
        ("版本", vision),
        ("Python", sys.version.split()[0]),
        ("平台", f"{platform.system()} {platform.release()}"),
        ("架构", platform.machine()),
        ("保存路径", dirs),
        ("默认端口", str(config.get('default_port', 1524))),
    ]

    for i, (label, value) in enumerate(info_rows):
        info_sizer.Add(make_info_label(panel4, label), (i, 0), (1, 1), wx.ALIGN_RIGHT | wx.ALIGN_CENTER_VERTICAL, 3)
        info_sizer.Add(make_info_value(panel4, value), (i, 1), (1, 1), wx.ALIGN_LEFT | wx.ALIGN_CENTER_VERTICAL, 3)

    info_sizer.AddGrowableCol(1, 1)
    panel4_sizer.Add(info_sizer, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 8)

    link_sizer = wx.BoxSizer(wx.HORIZONTAL)

    link_size = (110, 28)
    update_link = LinkButton.create_link_button(panel4, "https://yjymain.rth1.xyz/", "icons/link_small.png", "网站链接", link_size)
    github_link = LinkButton.create_link_button(panel4, "https://github.com/YJY-yc/Nodanium", "icons/link_small.png", "GitHub链接", link_size)

    if update_link:
        link_sizer.Add(update_link, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 3)
    if github_link:
        link_sizer.Add(github_link, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 3)

    panel4_sizer.Add(link_sizer, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 8)

    button_sizer = wx.BoxSizer(wx.HORIZONTAL)

    btn_size = (130, 32)
    btn_font = wx.Font(FontSize - 4, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL, faceName=fontname)

    network_info_button = wx.Button(panel4, label="显示网络信息", size=btn_size)
    network_info_button.SetFont(btn_font)
    button_sizer.Add(network_info_button, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 3)

    download_button_op = wx.Button(panel4, label="首选项", size=btn_size)
    download_button_op.SetFont(btn_font)
    button_sizer.Add(download_button_op, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 3)

    detail_button = wx.Button(panel4, label="详细信息", size=btn_size)
    detail_button.SetFont(btn_font)
    detail_button.SetToolTip("查看软件所用全部库与运行环境版本信息")
    detail_button.Bind(wx.EVT_BUTTON, lambda event: show_library_info_dialog(frame))
    button_sizer.Add(detail_button, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 3)

    panel4_sizer.Add(button_sizer, 0, wx.ALL | wx.ALIGN_CENTER_HORIZONTAL, 3)

    network_info_text = wx.TextCtrl(panel4, size=(-1, 120), style=wx.TE_MULTILINE | wx.TE_READONLY)
    panel4_sizer.Add(network_info_text, 1, wx.ALL | wx.EXPAND, 8)

    panel4_sizer.AddStretchSpacer(1)

    def on_network_info(event):
        import socket
        import subprocess
        info = ""

        hostname = socket.gethostname()
        info += f"主机名: {hostname}\n\n"

        addrinfo = socket.getaddrinfo(hostname, None)
        info += "IP地址:\n"
        for addr in addrinfo:
            info += f"  {addr[4][0]}\n"

        try:
            sys_type = platform.system()
            if sys_type == "Windows":
                result = ProcUtil.run(['ipconfig'], capture_output=True, text=True)
            else:
                result = ProcUtil.run(['ip', 'addr'], capture_output=True, text=True)
            info += "\n网关信息:\n"
            info += result.stdout
        except:
            info += "\n无法获取网关信息"

        network_info_text.SetValue(info)

    network_info_button.Bind(wx.EVT_BUTTON, on_network_info)

    def on_update_link(event):
        import webbrowser
        webbrowser.open("https://yjymain.rth1.xyz/")

    if update_link:
        update_link.Bind(wx.EVT_BUTTON, on_update_link)

    download_button_op.Bind(wx.EVT_BUTTON, options.options)

    panel4.SetSizer(panel4_sizer)

    panel0.SetBackgroundColour(wx.Colour(243, 243, 243))  
    
    main_sizer = wx.BoxSizer(wx.HORIZONTAL)
    
 
    left_panel = wx.Panel(panel0)
    left_panel.SetBackgroundColour(wx.Colour(255, 255, 255)) 
    left_sizer = wx.BoxSizer(wx.VERTICAL)
    
 
    title_text = wx.StaticText(left_panel, label="Nodanium")
    title_text.SetFont(wx.Font(30, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_BOLD))
    title_text.SetForegroundColour(wx.Colour(30, 30, 30))
    left_sizer.Add(title_text, 0, wx.TOP | wx.LEFT | wx.BOTTOM, 20)
    
    
    subtitle_text = wx.StaticText(left_panel, label=f"版本 {vision}")
    subtitle_text.SetForegroundColour(wx.Colour(100, 100, 100))
    subtitle_text.SetFont(wx.Font(12, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    left_sizer.Add(subtitle_text, 0, wx.LEFT | wx.BOTTOM, 30)
    

    update_title = wx.StaticText(left_panel, label="软件信息")
    update_title.SetForegroundColour(wx.Colour(50, 50, 50))
    update_title.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_SEMIBOLD))
    left_sizer.Add(update_title, 0, wx.LEFT | wx.BOTTOM, 10)
    

    update_text = wx.TextCtrl(left_panel, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.BORDER_NONE)
    update_text.SetBackgroundColour(wx.Colour(255, 255, 255))
    update_text.SetForegroundColour(wx.Colour(50, 50, 50))
    update_text.SetFont(wx.Font(12, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    left_sizer.Add(update_text, 1, wx.EXPAND | wx.LEFT | wx.RIGHT, 10)
    
    left_panel.SetSizer(left_sizer)
    main_sizer.Add(left_panel, 1, wx.EXPAND | wx.ALL, 20)
    

    right_panel = wx.Panel(panel0)
    right_panel.SetBackgroundColour(wx.Colour(255, 255, 255))  
    right_sizer = wx.BoxSizer(wx.VERTICAL)
    

    action_title = wx.StaticText(right_panel, label="开始")
    action_title.SetForegroundColour(wx.Colour(50, 50, 50))
    action_title.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_SEMIBOLD))
    right_sizer.Add(action_title, 0, wx.BOTTOM, 15)
    
    def on_new_download(event):
   
        try:
            import DownloadUI
            wx.CallAfter(lambda: DownloadUI.trigger_new_download(frame))
        except Exception as e:
            print(f"打开新建下载窗口错误: {e}")
            logging.error(f"打开新建下载窗口错误: {e}")
    
    new_download_btn = wx.Button(right_panel, label="新建下载")
    new_download_btn.SetBackgroundColour(wx.Colour(0, 122, 204))
    new_download_btn.SetForegroundColour(wx.Colour(255, 255, 255))
    new_download_btn.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    new_download_btn.SetMinSize((280, 40))
    new_download_btn.Bind(wx.EVT_BUTTON, on_new_download)
    _set_btn_icon(new_download_btn, "add.png")
    _add_press_feedback(new_download_btn)
    right_sizer.Add(new_download_btn, 0, wx.BOTTOM, 8)
    

    def on_open_save_path(event):
        # 按住 Alt 打开程序缓存目录，否则打开保存路径
      
        if wx.GetKeyState(wx.WXK_ALT):
            open_dir = target_folder
        else:
            open_dir = dirs
        if os.path.isdir(open_dir):
            if platform.system() == "Windows":
                os.startfile(open_dir)
            else:
                ProcUtil.popen(["xdg-open", open_dir])
    
    open_path_btn = wx.Button(right_panel, label="打开保存路径")
    open_path_btn.SetBackgroundColour(wx.Colour(230, 230, 230))
    open_path_btn.SetForegroundColour(wx.Colour(50, 50, 50))
    open_path_btn.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    open_path_btn.SetMinSize((280, 40))

    open_path_btn.Bind(wx.EVT_BUTTON, on_open_save_path)
    _set_btn_icon(open_path_btn, "view.png")
    _add_press_feedback(open_path_btn)
    right_sizer.Add(open_path_btn, 0, wx.BOTTOM, 8)
    

    pref_btn = wx.Button(right_panel, label="首选项")
    pref_btn.SetBackgroundColour(wx.Colour(230, 230, 230))
    pref_btn.SetForegroundColour(wx.Colour(50, 50, 50))
    pref_btn.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    pref_btn.SetMinSize((280, 40))
    pref_btn.Bind(wx.EVT_BUTTON, options.options)
    _set_btn_icon(pref_btn, "tool.png")
    _add_press_feedback(pref_btn)
    right_sizer.Add(pref_btn, 0, wx.BOTTOM, 8)
    

    def on_exit(event):
        _exit_program()
    
    exit_btn = wx.Button(right_panel, label="退出程序")
    exit_btn.SetBackgroundColour(wx.Colour(230, 230, 230))
    exit_btn.SetForegroundColour(wx.Colour(50, 50, 50))
    exit_btn.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    exit_btn.SetMinSize((280, 40))
    exit_btn.Bind(wx.EVT_BUTTON, on_exit)
    _set_btn_icon(exit_btn, "exit.png")
    _add_press_feedback(exit_btn)
    right_sizer.Add(exit_btn, 0, wx.BOTTOM, 8)
    


    try:
        import Adminchecker as _AC
        _is_admin = _AC.is_admin()
    except Exception:
        _is_admin = False

    def on_restart_elevated(event):
        if _is_admin:
            wx.MessageBox("程序已在特权身份下运行。", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        restart_as_elevated()

    elevate_label = "以管理员身份重启" if sys_type == "Windows" else "以 root 身份重启"
    elevate_btn = wx.Button(right_panel, label=elevate_label)
    elevate_btn.SetBackgroundColour(wx.Colour(230, 230, 230))
    elevate_btn.SetForegroundColour(wx.Colour(50, 50, 50))
    elevate_btn.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_NORMAL))
    elevate_btn.SetMinSize((280, 40))
    elevate_btn.Bind(wx.EVT_BUTTON, on_restart_elevated)
  
    _add_press_feedback(elevate_btn)
    right_sizer.Add(elevate_btn, 0, wx.BOTTOM, 8)
    

    separator = wx.StaticLine(right_panel, style=wx.LI_HORIZONTAL)
    separator.SetForegroundColour(wx.Colour(200, 200, 200))
    right_sizer.Add(separator, 0, wx.EXPAND | wx.TOP | wx.BOTTOM, 15)
    
    
    recent_title = wx.StaticText(right_panel, label="最近下载")
    recent_title.SetForegroundColour(wx.Colour(50, 50, 50))
    recent_title.SetFont(wx.Font(14, wx.FONTFAMILY_DEFAULT, wx.FONTSTYLE_NORMAL, wx.FONTWEIGHT_SEMIBOLD))
    right_sizer.Add(recent_title, 0, wx.BOTTOM, 10)
    

    recent_list = wx.ListCtrl(right_panel, style=wx.LC_REPORT | wx.LC_SINGLE_SEL | wx.BORDER_NONE)
    recent_list.SetBackgroundColour(wx.Colour(255, 255, 255))
    recent_list.SetForegroundColour(wx.Colour(50, 50, 50))
    
    header_attr = wx.ItemAttr()
    header_attr.SetBackgroundColour(wx.Colour(240, 240, 240))
    header_attr.SetTextColour(wx.Colour(100, 100, 100))
    recent_list.SetHeaderAttr(header_attr)
    recent_list.InsertColumn(0, '文件名', width=180)
    recent_list.InsertColumn(1, '日期', width=90)
    

    download_history_file = os.path.join(target_folder, 'History.json')
    if os.path.exists(download_history_file):
        try:
            with open(download_history_file, 'r', encoding='utf-8') as f:
                history_data = json.load(f)
                if isinstance(history_data, list):
                   
                    recent_items = history_data[-10:][::-1]
                    for item in recent_items:
                        filename = item.get('filename', '未知文件')
                        timestamp = item.get('timestamp', '')
                        recent_list.InsertItem(recent_list.GetItemCount(), filename)
                        recent_list.SetItem(recent_list.GetItemCount() - 1, 1, timestamp)
        except Exception as e:
            logging.error(f"加载下载历史失败: {e}")
    
    right_sizer.Add(recent_list, 1, wx.EXPAND, 0)
    right_panel.SetSizer(right_sizer)
    main_sizer.Add(right_panel, 0, wx.ALL | wx.EXPAND, 20)
    
    panel0.SetSizer(main_sizer)
    

    def fetch_update_info():
        try:
            with open("info.md", "r", encoding='utf-8') as f:
                info = f.read()
            wx.CallAfter(update_text.SetValue, info if info.strip() else "暂无更新信息")
        except FileNotFoundError:
            wx.CallAfter(update_text.SetValue, "Nodanium")
            logging.error("错误：info.md文件未找到")    
        except PermissionError:
            wx.CallAfter(update_text.SetValue, "Nodanium")
            logging.error("错误：没有权限读取文件")
        except Exception as e:
            wx.CallAfter(update_text.SetValue, f"获取信息失败: {str(e)}")
            logging.warning(f"获取信息失败: {str(e)}")
    
    threading.Thread(target=fetch_update_info, daemon=True).start()
    def fetch_update_info():
        try: 
            with open("info.md", "r", encoding='utf-8') as f:
                info = f.read()
            wx.CallAfter(update_text.SetValue, info if info.strip() else "暂无更新信息")
        except FileNotFoundError:
            wx.CallAfter(update_text.SetValue, "Nodanium")
            logging.error("错误：info.md文件未找到")    
        except PermissionError:
            wx.CallAfter(update_text.SetValue, "Nodanium")
            logging.error("错误：没有权限读取文件")
        except Exception as e:
            wx.CallAfter(update_text.SetValue, f"获取信息失败: {str(e)}")
            logging.warning(f"获取信息失败: {str(e)}")


    threading.Thread(target=fetch_update_info, daemon=True).start()

    listbook.ChangeSelection(0)



    def load_history():
        history_path = os.path.join(target_folder, "history.json")
        if os.path.exists(history_path):
            with open(history_path, 'r', encoding='utf-8') as f:
                return json.load(f)
        return []
    
    history_list = wx.ListCtrl(panel5, style=wx.LC_REPORT|wx.LC_SINGLE_SEL, pos=(10, 10), size=(max(100, windowPos[0]-170), max(100, windowPos[1]-130)))
    history_list.InsertColumn(0, 'URL', width=300)
    history_list.InsertColumn(1, '文件', width=200)
    history_list.InsertColumn(2, '时间', width=150)
    
   
    def on_right_click(event):
        try:
            menu = wx.Menu()
             
            copy_url_item = menu.Append(wx.ID_ANY, "复制URL")
       
            copy_filename_item = menu.Append(wx.ID_ANY, "复制文件名")
      
            delete_item = menu.Append(wx.ID_ANY, "删除")
            
            def on_copy_url(event):
                selected = history_list.GetFirstSelected()
                if selected != -1:
                    url = history_list.GetItem(selected, 0).GetText()
                    try:
                        if wx.TheClipboard.Open():
                            wx.TheClipboard.SetData(wx.TextDataObject(url))
                            wx.TheClipboard.Close()
                    except Exception as clipboard_error:
                        print(f"剪贴板操作失败: {clipboard_error}")
        
            def on_copy_filename(event):
                selected = history_list.GetFirstSelected()
                if selected != -1:
                    filename = history_list.GetItem(selected, 1).GetText()
                    try:
                        if wx.TheClipboard.Open():
                            wx.TheClipboard.SetData(wx.TextDataObject(filename))
                            wx.TheClipboard.Close()
                    except Exception as clipboard_error:
                        print(f"剪贴板操作失败: {clipboard_error}")
        
            def on_delete(event):
                selected = history_list.GetFirstSelected()
                if selected != -1:
                    history_list.DeleteItem(selected)
                    history = load_history()
                    del history[selected]
                    with open(os.path.join(target_folder, "history.json"), 'w', encoding='utf-8') as f:
                        json.dump(history, f, ensure_ascii=False, indent=4)
        
            history_list.Bind(wx.EVT_MENU, on_copy_url, copy_url_item)
            history_list.Bind(wx.EVT_MENU, on_copy_filename, copy_filename_item)
            history_list.Bind(wx.EVT_MENU, on_delete, delete_item)
            
 
            if hasattr(event, 'GetPosition'):
                pos = event.GetPosition()
            else:
                pos = wx.GetMousePosition()
            

            if sys_type == "Linux":
   
                history_list.PopupMenu(menu, pos)
            else:
                history_list.PopupMenu(menu, pos)
            
            menu.Destroy()
        except Exception as e:
            print(f"右键菜单错误: {e}")
            logging.error(f"右键菜单错误: {e}")
    def on_resize(event):
        new_size = frame.GetSize()

        history_list.SetSize((max(100, new_size[0] - 170), max(100, new_size[1] - 130)))
        event.Skip()
    
    frame.Bind(wx.EVT_SIZE, on_resize)
    try:
            
        for record in load_history():
            history_list.Append([
                record.get('url', ''),
                record.get('filename', ''),
                record.get('time', ''),
            ])
    except Exception as e:
        print(f"加载历史记录时出错: {e}")
        logging.error(f"加载历史记录时出错: {e}")


    tray = create_tray_icon(frame)

    import Shutdown as _Shutdown
    _Shutdown.register("tray", tray)
    _Shutdown.set_confirm_ui(not silence)

    global _hotkeys, _hotkey_frame
    _hotkey_frame = frame
    _hotkeys = Hotkeys.GlobalHotkeys()
    _Shutdown.register("hotkeys", _hotkeys)
    if _hotkeys.supported():
        for action_key, handler in _HOTKEY_HANDLERS.items():
            _hotkeys.set_callback(action_key, handler)
        reload_hotkeys()

    if silence:
        # 静默模式：只创建托盘，不显示窗口
        frame.Hide()
    else:
     
        try:
            frame.Layout()
            listbook.Layout()
        except Exception:
            pass
        frame.Show()

    _startup_aria2_and_ready()

    try:
        frame.Update()
        listbook.Refresh()
        listbook.Update()
    except Exception:
        pass

    def _force_first_paint():
        try:
            frame.Layout()
            listbook.Layout()
            listbook.Refresh()
            listbook.Update()
        except Exception as e:
            logging.warning(f"首次重绘失败: {e}")
    wx.CallAfter(_force_first_paint)

    app.MainLoop()

    if _Shutdown.is_stopping() or _Shutdown.is_finished():
        _Shutdown.finish(time.time() + _Shutdown.GRACE_SECONDS)