# Copyright (c) 2025-2026 YUJY(YJY-yc)
# This file is licensed under the MIT License.
# SPDX-License-Identifier: MIT
import wx
import wx.adv
import requests
import threading, os, time, shutil
from urllib.parse import urlparse
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
import platform

import sys
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from DownloadUI import add_download_record, refresh_download_list, download_history, load_download_history, save_download_history

def get_data_folder():
    """获取跨平台数据目录"""
    sys_type = platform.system()
    if sys_type == "Windows":
        return os.path.join(os.getenv('APPDATA', ''), "Nodanium")
    elif sys_type == "Linux":
        return os.path.join(os.path.expanduser("~"), ".Nodanium")
    else:
        return os.path.join(os.path.expanduser("~"), ".Nodanium")

def get_download_dir():
    appdata_dir = get_data_folder()
    config_path = os.path.join(appdata_dir, 'dir.txt')
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            return f.read().strip()
    except:
        return os.path.join(os.getcwd(), "downloads")

stop_download = False


def safe_ui_call(func, *args, **kwargs):
    """安全的跨线程 UI 更新：控件已销毁时静默跳过，避免
    “wrapped C/C++ object of type X has been deleted”。"""
    def _run():
        try:
            obj = getattr(func, "__self__", None)
            if obj is not None and hasattr(obj, "IsBeingDeleted") and obj.IsBeingDeleted():
                return
            func(*args, **kwargs)
        except RuntimeError:
            pass
        except Exception as e:
            print(f"UI 更新失败: {e}")
    try:
        wx.CallAfter(_run)
    except Exception:
        pass

# -------------------------- 批量空间检测 --------------------------
DISK_SPACE_RATIO_WARN = 200
DISK_SPACE_RATIO_STOP = 100
DISK_SPACE_PROBE_WORKERS = 8
DISK_SPACE_PROBE_TIMEOUT = (10, 20)


def _fmt_size_bytes(num):
    try:
        import NewDownloadCore as _core
        return _core.fmt_disk_size(int(num))
    except Exception:
        try:
            return f"{float(num) / 1024 / 1024:.2f}MiB"
        except Exception:
            return "--"


def probe_remote_size(url, headers=None):
    try:
        resp = requests.head(url, headers=headers or {}, allow_redirects=True,
                             verify=False, timeout=DISK_SPACE_PROBE_TIMEOUT)
        try:
            size = int(resp.headers.get("content-length") or 0)
            if size <= 0 and resp.status_code < 400:
                with requests.get(url, headers=headers or {}, stream=True,
                                  allow_redirects=True, verify=False,
                                  timeout=DISK_SPACE_PROBE_TIMEOUT) as get_resp:
                    size = int(get_resp.headers.get("content-length") or 0)
            return max(size, 0)
        finally:
            resp.close()
    except Exception as e:
        print(f"探测文件大小失败: {url} 错误: {e}")
        return 0


def probe_batch_sizes(items):
    def _one(item):
        url = item.get("url", "")
        return url, probe_remote_size(url, item.get("headers"))

    sizes = {}
    if not items:
        return sizes
    with ThreadPoolExecutor(max_workers=min(DISK_SPACE_PROBE_WORKERS, max(1, len(items)))) as executor:
        for url, size in executor.map(_one, items):
            sizes[url] = size
    return sizes


def describe_batch_disk_space(path, sizes, names=None):
    probe = path
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if parent == probe:
            break
        probe = parent
    free = shutil.disk_usage(probe or os.getcwd()).free
    names = list(names or [])
    sizes = list(sizes or [])
    known = [int(s) for s in sizes if s and int(s) > 0]
    unknown = len(sizes) - len(known)
    required = sum(known)
    ratio = (free / required * 100) if required > 0 else 10000.0
    level = "ok"
    if ratio < DISK_SPACE_RATIO_STOP:
        level = "stop"
    elif ratio < DISK_SPACE_RATIO_WARN:
        level = "warn"
    lines = []
    line = f"目标位置空间不足：可用空间 {_fmt_size_bytes(free)}，不足批次总大小 {_fmt_size_bytes(required)} 的 200%" \
        if level == "warn" else \
        f"目标位置空间不足：可用空间 {_fmt_size_bytes(free)} 小于批次总大小 {_fmt_size_bytes(required)}"
    if level != "ok":
        lines.append(line)
    lines.append(f"保存目录：{path}")
    lines.append(f"批次文件数：{len(sizes)}（已探测 {len(known)}，未探测 {unknown}）")
    lines.append(f"批次总大小：{_fmt_size_bytes(required)}")
    lines.append(f"可用空间：{_fmt_size_bytes(free)}")
    lines.append(f"可用空间占批次总大小：{ratio:.0f}%（提示阈值 {DISK_SPACE_RATIO_WARN}%，警告阈值 {DISK_SPACE_RATIO_STOP}%）")
    if level == "stop":
        lines.append("继续可能因空间耗尽而中断，建议清理磁盘或更换保存目录。")
    elif level == "warn":
        lines.append("建议预留更多空间，避免下载过程中写满分区。")
    return {"level": level, "free": free, "required": required, "ratio": ratio,
            "known": len(known), "unknown": unknown, "text": "\n".join(lines)}


def ask_batch_disk_space_ui(summary):
    level = summary.get("level")
    if level == "stop":
        ret = wx.MessageBox(summary["text"], "空间不足警告",
                            wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING)
        return ret == wx.YES
    if level == "warn":
        ret = wx.MessageBox(summary["text"], "空间不足提示",
                            wx.YES_NO | wx.YES_DEFAULT | wx.ICON_INFORMATION)
        return ret == wx.YES
    return True


def create_download_window(parent, urls, thread_count, main_site, download_dir, folder_name, list_ctrl=None, image_list=None, chunk_size=1024*1024):
   
    folder_path = os.path.join(download_dir, folder_name)
    os.makedirs(folder_path, exist_ok=True)

    
    download_window = wx.Frame(parent, title=f"批量下载 - {folder_name}", size=(400, 300))
    panel = wx.Panel(download_window)
    vbox = wx.BoxSizer(wx.VERTICAL)
    
    new_gauge = wx.Gauge(panel, range=100)
    new_remaining_label = wx.StaticText(panel, label="剩余项: 0")
    new_undownloaded_list = wx.ListBox(panel, style=wx.LB_SINGLE)
    new_export_btn = wx.Button(panel, label="导出未下载列表")
    
    vbox.Add(new_gauge, 0, wx.ALL|wx.EXPAND, 10)
    vbox.Add(new_remaining_label, 0, wx.ALL|wx.CENTER, 5)
    vbox.Add(new_undownloaded_list, 1, wx.ALL|wx.EXPAND, 10)
    
    stop_btn = wx.Button(panel, label="停止下载")
    end_and_export_btn = wx.Button(panel, label="结束并导出")
    
    hbox = wx.BoxSizer(wx.HORIZONTAL)
    hbox.Add(new_export_btn, 0, wx.ALL|wx.CENTER, 5)
    hbox.Add(stop_btn, 0, wx.ALL|wx.CENTER, 5)
    hbox.Add(end_and_export_btn, 0, wx.ALL|wx.CENTER, 5)
    vbox.Add(hbox, 0, wx.ALL|wx.CENTER, 10)

  
    if hasattr(parent, 'download_items') and parent.download_items:
        download_window.download_items = parent.download_items

    def on_close(event):
        global stop_download
        stop_download = True
        download_window.Destroy()
    
    download_window.Bind(wx.EVT_CLOSE, on_close)
    new_export_btn.Bind(wx.EVT_BUTTON, lambda event: on_export(download_window, new_undownloaded_list))
    
    panel.SetSizer(vbox)
    # 顶层窗口需有 sizer，否则子控件在 GTK 下可能被分配到 4px 空间
    _win_sizer = wx.BoxSizer(wx.VERTICAL)
    _win_sizer.Add(panel, 1, wx.EXPAND)
    download_window.SetSizer(_win_sizer)
    download_window.Show()
    
    stop_btn.Bind(wx.EVT_BUTTON, lambda event: on_stop(download_window))
    end_and_export_btn.Bind(wx.EVT_BUTTON, lambda event: on_end_and_export(download_window, new_undownloaded_list))
    
    threading.Thread(
        target=start_download, 
        args=(urls, thread_count, new_gauge, new_remaining_label, new_undownloaded_list, main_site, folder_path, download_window, list_ctrl, image_list, folder_name, chunk_size)
    ).start()

def on_end_and_export(window, undownloaded_list):
    global stop_download
    stop_download = True
    wx.CallAfter(on_export, window, undownloaded_list)
    wx.CallAfter(window.Close)

def on_stop(window):
    global stop_download
    stop_download = True
    wx.MessageBox("下载已停止", "提示", wx.OK|wx.ICON_INFORMATION)
    try:
        window.Close()
    except Exception:
        pass
def create_download_app():
    app = wx.App(False)
    frame = wx.Frame(None, title="批量下载", size=(600, 500))
    
    panel = wx.Panel(frame)
    vbox = wx.BoxSizer(wx.VERTICAL)
    frame.urls = []
    
    hbox0 = wx.BoxSizer(wx.HORIZONTAL)
    import_btn = wx.Button(panel, label="导入网址文件")
    hbox0.Add(import_btn, 0, wx.ALL|wx.CENTER, 5)
    vbox.Add(hbox0, 0, wx.EXPAND|wx.LEFT|wx.RIGHT|wx.TOP, 10)
    
    appdata_dir = os.getenv('APPDATA')
    config_path = os.path.join(appdata_dir, 'Nodanium', 'dir.txt')
    try:
        with open(config_path, 'r', encoding='utf-8') as f:
            download_dir = f.read().strip()
    except:
        download_dir = os.path.join(os.getcwd(), "downloads")
    
  
    hbox_folder = wx.BoxSizer(wx.HORIZONTAL)
    folder_label = wx.StaticText(panel, label="文件夹名称:")
    import uuid
    unique_id = str(uuid.uuid4())[:6]  # 生成唯一标识符
    folder_text = wx.TextCtrl(panel, value=f"批量下载_{time.strftime('%Y%m%d_%H%M%S')}_{unique_id}")
    hbox_folder.Add(folder_label, 0, wx.ALL|wx.CENTER, 5)
    hbox_folder.Add(folder_text, 1, wx.ALL|wx.EXPAND, 5)
    vbox.Add(hbox_folder, 0, wx.EXPAND|wx.LEFT|wx.RIGHT|wx.TOP, 10)
    
    hbox3 = wx.BoxSizer(wx.HORIZONTAL)
    main_site_label = wx.StaticText(panel, label="主网站:")
    main_site_text = wx.TextCtrl(panel)
    hbox3.Add(main_site_label, 0, wx.ALL|wx.CENTER, 5)
    hbox3.Add(main_site_text, 1, wx.ALL|wx.EXPAND, 5)
    vbox.Add(hbox3, 0, wx.EXPAND|wx.LEFT|wx.RIGHT|wx.TOP, 10)
    
    hbox2 = wx.BoxSizer(wx.HORIZONTAL)
    thread_label = wx.StaticText(panel, label="线程数:")
    thread_spin = wx.SpinCtrl(panel, min=1, max=10, initial=4)
    hbox2.Add(thread_label, 0, wx.ALL|wx.CENTER, 5)
    hbox2.Add(thread_spin, 1, wx.ALL|wx.EXPAND, 5)
    vbox.Add(hbox2, 0, wx.EXPAND|wx.LEFT|wx.RIGHT|wx.TOP, 10)
    
    undownloaded_list = wx.ListBox(panel, style=wx.LB_SINGLE)
    vbox.Add(undownloaded_list, 1, wx.ALL|wx.EXPAND, 10)

    download_btn = wx.Button(panel, label="开始下载")
    vbox.Add(download_btn, 0, wx.ALL|wx.CENTER, 10)

    import_btn.Bind(wx.EVT_BUTTON, lambda event: frame.urls.extend(on_import(frame, undownloaded_list)))
    
    download_btn.Bind(wx.EVT_BUTTON, lambda event: create_download_window(
        frame, 
        frame.urls,  
        thread_spin.GetValue(), 
        main_site_text.GetValue(), 
        download_dir,
        folder_text.GetValue()
    ))
     
    panel.SetSizer(vbox)
    # 顶层窗口需有 sizer，否则子控件在 GTK 下可能被分配到 4px 空间
    _win_sizer = wx.BoxSizer(wx.VERTICAL)
    _win_sizer.Add(panel, 1, wx.EXPAND)
    frame.SetSizer(_win_sizer)
    frame.Show()
    app.MainLoop()

def on_import(frame, undownloaded_list):
    with wx.FileDialog(frame, "选择网址文件", wildcard="Text files (*.txt)|*.txt|JSON files (*.json)|*.json",
                     style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST) as fileDialog:
        if fileDialog.ShowModal() == wx.ID_CANCEL:
            return []
        
        path = fileDialog.GetPath()
        try:
            
            if path.lower().endswith('.json'):
               
                import json
                with open(path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        urls = []
                        download_items = [] 
                        for item in data:
                            if isinstance(item, dict) and 'url' in item:
                                url = item['url']
                                filename = item.get('filename', '')
                              
                                urls.append(url)
                              
                                download_items.append({"url": url, "filename": filename})
                        wx.MessageBox(f"成功导入 {len(urls)} 个网址", "提示", wx.OK|wx.ICON_INFORMATION)
                        undownloaded_list.Set(urls) 
              
                        frame.download_items = download_items
                        return urls
                    else:
                        wx.MessageBox("JSON格式错误：应为数组格式", "错误", wx.OK|wx.ICON_ERROR)
                        return []
            else:
                # TXT格式导入
                with open(path, 'r', encoding='utf-8') as f:
                    urls = [line.strip() for line in f if line.strip()]
                    wx.MessageBox(f"成功导入 {len(urls)} 个网址", "提示", wx.OK|wx.ICON_INFORMATION)
                    undownloaded_list.Set(urls) 
                    return urls
        except json.JSONDecodeError as e:
            wx.MessageBox(f"JSON解析失败: {str(e)}", "错误", wx.OK|wx.ICON_ERROR)
            return []
        except Exception as e:
            wx.MessageBox(f"导入文件失败: {str(e)}", "错误", wx.OK|wx.ICON_ERROR)
            return []
        



def on_export(frame, undownloaded_list):
    undownloaded_urls = undownloaded_list.GetItems()
    if not undownloaded_urls:
        wx.MessageBox("没有未下载的网址", "提示", wx.OK|wx.ICON_INFORMATION)
        return
    
    with wx.FileDialog(frame, "保存未下载列表", wildcard="Text files (*.txt)|*.txt",
                     style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT) as fileDialog:
        if fileDialog.ShowModal() == wx.ID_CANCEL:
            return
        
        path = fileDialog.GetPath()
        try:
            with open(path, 'w', encoding='utf-8') as f:
                f.write('\n'.join(undownloaded_urls))
            wx.MessageBox("未下载列表导出成功", "提示", wx.OK|wx.ICON_INFORMATION)
        except Exception as e:
            wx.MessageBox(f"导出失败: {str(e)}", "错误", wx.OK|wx.ICON_ERROR)
def start_download(urls, thread_count, gauge, remaining_label, undownloaded_list, main_site, download_dir, window, list_ctrl=None, image_list=None, folder_name="", chunk_size=1024*1024):
    global stop_download
    stop_download = False
    
    if not urls:
        wx.MessageBox("请先导入网址文件", "错误", wx.OK|wx.ICON_ERROR)
        return

    download_items = []
    if hasattr(window, 'download_items') and window.download_items:
        download_items = list(window.download_items)
    else:
        for url_item in urls:
            url = url_item
            filename = ""
            if " (文件名: " in url_item and url_item.endswith(")"):
                parts = url_item.split(" (文件名: ")
                if len(parts) == 2:
                    url = parts[0]
                    filename = parts[1][:-1]
            download_items.append({"url": url, "filename": filename})

    if list_ctrl and image_list:
        parent_dir = os.path.dirname(download_dir)
        import uuid
        batch_id = str(uuid.uuid4())
        if not download_history:
            load_download_history()
            print("在添加记录前强制加载download_history")

        folder_record = add_download_record(
            url="批量下载文件夹",
            filename=folder_name,
            save_path=parent_dir,
            status="N/A",
            file_size=0,
            download_items=download_items,
            batch_id=batch_id
        )
        refresh_download_list(list_ctrl, image_list)
    else:
        print("独立下载模式：不添加下载记录到主界面")

    if main_site and not main_site.endswith('/'):
        main_site += '/'

    if not precheck_batch_disk_space(download_items, main_site, download_dir):
        safe_ui_call(gauge.Hide)
        safe_ui_call(remaining_label.Hide)
        safe_ui_call(undownloaded_list.Show)
        safe_ui_call(window.Layout)
        return


    safe_ui_call(undownloaded_list.Set, urls)
    
    total = len(urls)
    completed = 0
    
    with ThreadPoolExecutor(max_workers=thread_count) as executor:
        futures = []
        for item in download_items:
            if stop_download:  
                break
            
            current_url = item['url']
            item_filename = item.get('filename', '') 
            
            if main_site and not current_url.startswith('http'):
                current_url = main_site + current_url
            
       
            future = executor.submit(download_file, current_url, download_dir, False, item_filename, chunk_size)
            futures.append((current_url, future))
        
        while completed < total and not stop_download:
            for url_future in futures:
                current_url, future = url_future
                if future.done():
                    completed += 1
                    result = future.result()
                    if result:
        
                        try:
                            index = undownloaded_list.FindString(current_url)
                            if index != wx.NOT_FOUND:
                                safe_ui_call(undownloaded_list.Delete, index)
                        except Exception as e:
                            print(f"删除URL失败: {current_url}, 错误: {e}")
                    progress = int(completed/total*100)
                    safe_ui_call(gauge.SetValue, progress)
                    safe_ui_call(remaining_label.SetLabel, f"剩余项: {total - completed}")
                   
                    futures.remove(url_future)
            wx.MilliSleep(50)
    

    if list_ctrl and image_list:
        # 计算文件数量、文件夹大小等详细信息
        folder_stats = {
            "file_count": 0,
            "folder_size": 0,
            "success_count": 0,
            "failed_count": 0
        }
        
        if os.path.exists(download_dir):
            for root, dirs, files in os.walk(download_dir):
                folder_stats["file_count"] += len(files)
                for file in files:
                    file_path = os.path.join(root, file)
                    try:
                        folder_stats["folder_size"] += os.path.getsize(file_path)
                        folder_stats["success_count"] += 1
                    except:
                        folder_stats["failed_count"] += 1
        

        try:

            print(f"开始更新记录，batch_id: {batch_id}, folder_name: {folder_name}")
            
            # download_history已经被正确加载
            if not download_history:
                load_download_history()
                
            print(f"当前记录数量: {len(download_history)}")
            

            initial_count = len(download_history)
            
            # 确定下载状态
            final_status = "已停止" if stop_download else "已完成"
            print(f"下载状态: {final_status}, 完成数量: {completed}/{total}")
            

            updated = False
            for i, record in enumerate(download_history):
                record_batch_id = record.get("batch_id")
                if record_batch_id and record_batch_id == batch_id:
                    print(f"找到batch_id匹配的记录，索引: {i}")
                    record["status"] = final_status
                    record["file_size"] = folder_stats["folder_size"]

                    record["file_count"] = folder_stats["file_count"]
                    record["success_count"] = folder_stats["success_count"]
                    record["failed_count"] = folder_stats["failed_count"]

                    record["completed"] = completed
                    record["total"] = total
                    updated = True
                    print(f"记录更新成功: {record}")
                    break
     
            if not updated:
                print("batch_id匹配失败，尝试文件夹名称匹配")
                for i, record in enumerate(download_history):
                    if (record.get("filename") == folder_name and 
                        record.get("url") == "批量下载文件夹"):
                        print(f"找到文件夹名称匹配的记录，索引: {i}")
                        record["status"] = final_status
                        record["file_size"] = folder_stats["folder_size"]

                        record["file_count"] = folder_stats["file_count"]
                        record["success_count"] = folder_stats["success_count"]
                        record["failed_count"] = folder_stats["failed_count"]
                        record["completed"] = completed
                        record["total"] = total

                        if "batch_id" not in record:
                            record["batch_id"] = batch_id
                        updated = True
                        print(f"记录更新成功: {record}")
                        break
            

            if not updated:
                print("前两种方法都失败，检查历史记录状态")
                current_count = len(download_history)
                if current_count < initial_count:
                    print(f"警告：历史记录数量从{initial_count}减少到{current_count}，可能被重置")

                    load_download_history()
                    print(f"重新加载后记录数量: {len(download_history)}")

                    for i, record in enumerate(download_history):
                        record_batch_id = record.get("batch_id")
                        if record_batch_id and record_batch_id == batch_id:
                            print(f"重新加载后找到batch_id匹配的记录，索引: {i}")
                            record["status"] = final_status
                            record["file_size"] = folder_stats["folder_size"]

                            record["file_count"] = folder_stats["file_count"]
                            record["success_count"] = folder_stats["success_count"]
                            record["failed_count"] = folder_stats["failed_count"]
                            record["completed"] = completed
                            record["total"] = total
                            updated = True
                            break
            

            if not updated:
                print("重新加载后仍然匹配失败，尝试索引匹配")

                for i in range(len(download_history)-1, -1, -1):
                    record = download_history[i]
                    if record.get("url") == "批量下载文件夹":
                        print(f"找到索引匹配的记录，索引: {i}")
                        record["status"] = final_status
                        record["file_size"] = folder_stats["folder_size"]

                        record["file_count"] = folder_stats["file_count"]
                        record["success_count"] = folder_stats["success_count"]
                        record["failed_count"] = folder_stats["failed_count"]
                        record["completed"] = completed
                        record["total"] = total
                        record["batch_id"] = batch_id  # 确保设置batch_id
                        updated = True
                        print(f"记录更新成功: {record}")
                        break
            
            if not updated:
                print("警告：未能找到匹配的记录进行更新")

                add_download_record(
                    url="批量下载文件夹", 
                    filename=folder_name, 
                    save_path=parent_dir,
                    status=final_status, 
                    file_size=folder_stats["folder_size"],
                    download_items=download_items,
                    batch_id=batch_id,
                    completed=completed,
                    total=total,
                    file_count=folder_stats["file_count"],
                    success_count=folder_stats["success_count"],
                    failed_count=folder_stats["failed_count"]
                )
                print("已创建新记录")
            else:
                save_download_history()
            
        except Exception as e:
            print(f"更新记录时发生错误: {e}")

            import traceback
            traceback.print_exc()
        
        refresh_download_list(list_ctrl, image_list)
    safe_ui_call(gauge.Hide)
    safe_ui_call(remaining_label.Hide)
    safe_ui_call(undownloaded_list.Show)
    safe_ui_call(undownloaded_list.SetFocus)
    safe_ui_call(window.Layout)
    safe_ui_call(_close_batch_window, window)

def _close_batch_window(window):
    try:
        if window is None or not window or window.IsBeingDeleted():
            return
        window.Close()
    except Exception:
        pass

def precheck_batch_disk_space(download_items, main_site, download_dir):
    probe_items = []
    for item in download_items:
        current_url = item.get("url", "")
        if main_site and current_url and not current_url.startswith("http"):
            current_url = main_site + current_url
        probe_items.append({"url": current_url, "headers": _resolve_item_headers(current_url, item)})
    sizes_map = probe_batch_sizes(probe_items)
    names = [os.path.basename(urlparse(i["url"]).path) or i["url"] for i in probe_items]
    summary = describe_batch_disk_space(download_dir, [sizes_map.get(i["url"], 0) for i in probe_items], names)
    if summary["level"] == "ok":
        return True
    if wx.GetApp() is None:
        print(f"[空间检测] {summary['text']}")
        return True
    result = {"ok": False}
    done = threading.Event()

    def _ask():
        try:
            result["ok"] = ask_batch_disk_space_ui(summary)
        finally:
            done.set()

    wx.CallAfter(_ask)
    done.wait()
    return bool(result["ok"])


def _resolve_item_headers(url, item):
    headers = dict(item.get("headers") or {}) if isinstance(item, dict) else {}
    try:
        import SiteHeaders
        headers = SiteHeaders.resolve_headers(url, item.get("filename", ""), "", headers)
    except Exception:
        pass
    return headers


def _ask_ui_confirm(msg, title, style):
    result = {"ok": False}
    done = threading.Event()

    def _ask():
        try:
            result["ok"] = wx.MessageBox(msg, title, style) == wx.YES
        finally:
            done.set()

    wx.CallAfter(_ask)
    done.wait()
    return bool(result["ok"])


def _confirm_file_disk_space(local_path, filename, total_size):
    if not total_size or total_size <= 0:
        return True
    try:
        free = shutil.disk_usage(os.path.dirname(local_path) or os.getcwd()).free
    except Exception:
        return True
    ratio = free / total_size * 100
    if ratio >= DISK_SPACE_RATIO_WARN:
        return True
    text = (f"目标位置空间不足：可用空间 {_fmt_size_bytes(free)}，"
            f"占文件 {filename} 大小的 {ratio:.0f}%\n"
            f"保存目录：{os.path.dirname(local_path)}")
    if wx.GetApp() is None:
        print(f"[空间检测] {text}")
        return ratio >= DISK_SPACE_RATIO_STOP
    if ratio < DISK_SPACE_RATIO_STOP:
        return _ask_ui_confirm(text + "\n继续可能因空间耗尽而中断，建议清理磁盘或更换保存目录。",
                               "空间不足警告", wx.YES_NO | wx.NO_DEFAULT | wx.ICON_WARNING)
    return _ask_ui_confirm(text + "\n建议预留更多空间，避免写满分区。",
                           "空间不足提示", wx.YES_NO | wx.YES_DEFAULT | wx.ICON_INFORMATION)


def download_file(url, download_dir, add_single_record=True, filename="", chunk_size=1024*8):
    try:
        if stop_download:  
            return False
            
        ua = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
        headers = {
            "User-Agent": ua,
            "Accept": "*/*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        # 站点式请求头：按下载 URL 域名合并站点请求头与 Cookie
        try:
            import SiteHeaders
            resolved = SiteHeaders.resolve_headers(url, filename or "", download_dir, {
                "User-Agent": ua, "Accept": "*/*",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            })
            if resolved:
                headers = resolved
        except Exception:
            pass
        
        response = requests.get(url, stream=True, headers=headers, verify=False, timeout=(15, 90))
        if response.status_code != 200:
            print(f"下载失败: {url} 状态码: {response.status_code}")
            return False
            
        os.makedirs(download_dir, exist_ok=True)
        

        if not filename:  
            from urllib.parse import unquote
            filename = unquote(os.path.basename(urlparse(url).path))
            if not filename:
                filename = "download_" + str(int(time.time())) + ".bin"
        else:
            from urllib.parse import unquote
            filename = unquote(filename)
        local_path = os.path.join(download_dir, filename)
        if not _confirm_file_disk_space(local_path, filename,
                                        int(response.headers.get("content-length") or 0)):
            return False
        
        with open(local_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=chunk_size):
                if chunk:
                    if stop_download:
                        f.close()
                        os.remove(local_path)
                        return False
                    f.write(chunk)
        
        print(f"文件保存成功: {local_path}")
        
        

        if add_single_record:
            import sys
            sys.path.append(os.path.dirname(os.path.abspath(__file__)))
            from DownloadUI import add_download_record, refresh_download_list
            add_download_record(url, filename, download_dir, "已完成", os.path.getsize(local_path))
        
        return True
        
    except requests.exceptions.RequestException as e:
        print(f"下载请求失败: {url} 错误: {str(e)}")
        return False
    except IOError as e:
        print(f"文件保存失败: {url} 错误: {str(e)}")
        return False
    except Exception as e:
        print(f"未知错误: {url} 错误: {str(e)}")
        return False


if __name__ == "__main__":
    create_download_app()