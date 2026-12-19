import json
import os
import platform
import subprocess
import sys
import threading
import time
from datetime import datetime

import wx
import wx.aui

import CrawlFramework as cf
import CrawlScheduler as cs
from CrawlStore import CrawlStore

C_BG = wx.Colour(255, 255, 255)
C_PRIMARY = wx.Colour(0, 122, 204)
C_BTN = wx.Colour(230, 230,230)
C_TEXT = wx.Colour(50, 50, 50)
C_TITLE = wx.Colour(30, 30, 30)
C_DESC = wx.Colour(100, 100, 100)
C_LINE = wx.Colour(200, 200, 200)
C_HEADER = wx.Colour(240, 240, 240)
C_BAR = wx.Colour(243, 243, 243)
C_OK = wx.Colour(60, 160, 90)
C_ERR = wx.Colour(200, 60, 60)
C_IDLE = wx.Colour(120, 120, 120)
C_SELECT = wx.Colour(232, 242, 252)

STATUS_TEXT = {"running": "运行中", "done": "完成", "error": "失败", "stopped": "已停止"}


class CrawlScriptList(wx.ListCtrl):
    def __init__(self, parent):
        super().__init__(parent, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, size=(260, -1))
        self.InsertColumn(0, "启用", width=56)
        self.InsertColumn(1, "脚本", width=180)
        self.InsertColumn(2, "状态", width=76)
        self.InsertColumn(3, "下次运行", width=140)
        self._enabled = {}
        self._status = {}
        try:
            # 紧凑行高，接近 pyspider 列表观感
            self.SetItemCount(0)
        except Exception:
            pass

    def set_rows(self, scripts, selected_id=None):
        lc = self
        if selected_id is None or selected_id == "":
            sel = lc.GetFirstSelected()
            if sel >= 0:
                selected_id = getattr(self, "_row_sids", {}).get(sel)
        rows = []
        for s in scripts:
            sched = s.get("schedule") or {}
            rows.append([
                "☑" if self.is_enabled(s["id"]) else "☐",
                s.get("title") or s.get("id", ""),
                self._status.get(s["id"], "空闲"),
                sched.get("next_run", "") if sched.get("enabled") else "",
            ])
        old = lc.GetItemCount()
        for i, cells in enumerate(rows):
            if i >= old:
                lc.InsertItem(i, cells[0])
            for c, val in enumerate(cells):
                if lc.GetItemText(i, c) != val:
                    lc.SetItem(i, c, val)
            lc.SetItemData(i, i)
        for i in range(lc.GetItemCount() - 1, len(rows) - 1, -1):
            lc.DeleteItem(i)
        lc._row_sids = {i: s["id"] for i, s in enumerate(scripts)}
        if selected_id is not None:
            for i, s in enumerate(scripts):
                if s["id"] == selected_id:
                    lc.Select(i)
                    lc.Focus(i)
                    break

    def is_enabled(self, sid: str) -> bool:
        return self._enabled.get(sid, True)

    def set_enabled(self, sid: str, val: bool) -> None:
        self._enabled[sid] = val

    def set_status(self, sid: str, text: str) -> None:
        self._status[sid] = text

    def set_enabled_map(self, m):
        self._enabled.update(m)


class CrawlPanel(wx.Panel):
    def __init__(self, parent, frame=None):
        super().__init__(parent)
        self.frame = frame
        self.store = CrawlStore()
        self.scripts = []
        self.procs = {}
        self.threads = {}
        self.auto_links = {}
        self.auto_titles = {}
        self.auto_done = set()
        self.selected_script = None
        self._pool_timer = wx.Timer(self)
        self.Bind(wx.EVT_TIMER, self._on_pool_timer, self._pool_timer)
        self._build()
        self._install_preset_schedules()
        self.refresh_scripts()
        self.start_scheduler()
        self._pool_timer.StartOnce(3000)

    def _build(self):
        import wx.aui
        self.SetBackgroundColour(C_BG)
        self.aui = wx.aui.AuiManager(self)
        self._apply_aui_colors()

        bar = wx.Panel(self)
        bar.SetBackgroundColour(C_BAR)
        bar_sizer = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_run = wx.Button(bar, label="运行")
        self.btn_stop = wx.Button(bar, label="停止")
        self.btn_refresh = wx.Button(bar, label="刷新")
        self.btn_open_dir = wx.Button(bar, label="打开脚本目录")
        self.btn_import = wx.Button(bar, label="导入脚本")
        self.btn_cookie = wx.Button(bar, label="Cookie")
        self.btn_panes = wx.Button(bar, label="面板 ▾")
        for b in (self.btn_run, self.btn_stop, self.btn_refresh, self.btn_open_dir, self.btn_import, self.btn_cookie, self.btn_panes):
            b.SetBackgroundColour(C_BTN)
            b.SetForegroundColour(C_TEXT)
        self.btn_run.SetBackgroundColour(C_PRIMARY)
        self.btn_run.SetForegroundColour(wx.Colour(255, 255, 255))
        for b in (self.btn_run, self.btn_stop, self.btn_refresh, self.btn_open_dir, self.btn_import, self.btn_cookie, self.btn_panes):
            bar_sizer.Add(b, 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        self.info_label = wx.StaticText(bar, label="")
        self.info_label.SetForegroundColour(C_DESC)
        bar_sizer.Add(self.info_label, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        bar.SetSizer(bar_sizer)

        left = wx.Panel(self)
        left.SetBackgroundColour(C_BG)
        left_sizer = wx.BoxSizer(wx.VERTICAL)
        self.script_list = CrawlScriptList(left)
        left_sizer.Add(self.script_list, 1, wx.EXPAND | wx.ALL, 4)
        self.plan_btn = wx.Button(left, label="计划设置")
        self.plan_btn.SetBackgroundColour(C_BTN)
        self.plan_btn.SetForegroundColour(C_TEXT)
        left_btns = wx.BoxSizer(wx.HORIZONTAL)
        self.uninstall_btn = wx.Button(left, label="卸载")
        self.uninstall_btn.SetBackgroundColour(C_BTN)
        self.uninstall_btn.SetForegroundColour(C_TEXT)
        left_btns.Add(self.uninstall_btn, 0, wx.ALL, 4)
        left_btns.AddStretchSpacer(1)
        left_btns.Add(self.plan_btn, 0, wx.ALL, 4)
        left_sizer.Add(left_btns, 0, wx.EXPAND)
        left.SetSizer(left_sizer)
        self.script_list.SetDropTarget(ScriptDropTarget(self))

        right = wx.Panel(self)
        right.SetBackgroundColour(C_BG)
        right_sizer = wx.BoxSizer(wx.VERTICAL)

        self.title_label = wx.StaticText(right, label="请选择脚本")
        f = self.title_label.GetFont()
        f.SetPointSize(f.GetPointSize() + 3)
        f.SetWeight(wx.FONTWEIGHT_BOLD)
        self.title_label.SetFont(f)
        self.title_label.SetForegroundColour(C_TITLE)
        right_sizer.Add(self.title_label, 0, wx.ALL | wx.EXPAND, 8)
        self.desc_label = wx.StaticText(right, label="")
        self.desc_label.SetForegroundColour(C_DESC)
        self.desc_label.Wrap(600)
        right_sizer.Add(self.desc_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)
        self.meta_label = wx.StaticText(right, label="")
        self.meta_label.SetForegroundColour(C_DESC)
        right_sizer.Add(self.meta_label, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 8)

        hb = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_open_edit = wx.Button(right, label="用外部编辑器打开")
        self.btn_open_edit.SetBackgroundColour(C_BTN)
        self.btn_open_edit.SetForegroundColour(C_TEXT)
        self.btn_run_params = wx.Button(right, label="带参数运行")
        self.btn_run_params.SetBackgroundColour(C_BTN)
        self.btn_run_params.SetForegroundColour(C_TEXT)
        hb.Add(self.btn_open_edit, 0, wx.ALL, 4)
        hb.Add(self.btn_run_params, 0, wx.ALL, 4)
        right_sizer.Add(hb, 0, wx.LEFT | wx.RIGHT | wx.BOTTOM, 4)

        right_sizer.Add(wx.StaticText(right, label="任务记录"), 0, wx.LEFT | wx.TOP, 8)
        self.task_list = wx.ListCtrl(right, style=wx.LC_REPORT | wx.LC_SINGLE_SEL, size=(-1, 120))
        self.task_list.InsertColumn(0, "任务", width=60)
        self.task_list.InsertColumn(1, "状态", width=70)
        self.task_list.InsertColumn(2, "触发", width=70)
        self.task_list.InsertColumn(3, "开始时间", width=150)
        self.task_list.InsertColumn(4, "请求", width=60)
        self.task_list.InsertColumn(5, "结果", width=60)
        right_sizer.Add(self.task_list, 0, wx.EXPAND | wx.ALL, 4)

        hb2 = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_task_detail = wx.Button(right, label="任务详情")
        self.btn_task_detail.SetBackgroundColour(C_BTN)
        self.btn_task_detail.SetForegroundColour(C_TEXT)
        self.btn_export = wx.Button(right, label="导出结果")
        self.btn_export.SetBackgroundColour(C_BTN)
        self.btn_export.SetForegroundColour(C_TEXT)
        self.btn_send_links = wx.Button(right, label="链接到网页筛选")
        self.btn_send_links.SetBackgroundColour(C_BTN)
        self.btn_send_links.SetForegroundColour(C_TEXT)
        hb2.Add(self.btn_task_detail, 0, wx.LEFT | wx.RIGHT, 4)
        hb2.Add(self.btn_export, 0, wx.LEFT | wx.RIGHT, 4)
        hb2.Add(self.btn_send_links, 0, wx.LEFT | wx.RIGHT, 4)
        right_sizer.Add(hb2, 0, wx.BOTTOM, 4)

        right_sizer.Add(wx.StaticText(right, label="运行日志"), 0, wx.LEFT | wx.TOP, 8)
        self.log_text = wx.TextCtrl(right, style=wx.TE_MULTILINE | wx.TE_READONLY | wx.TE_WORDWRAP, size=(-1, 160))
        self.log_text.SetFont(wx.Font(wx.FontInfo(10).Family(wx.FONTFAMILY_TELETYPE)))
        self.log_text.SetBackgroundColour(C_BG)
        right_sizer.Add(self.log_text, 1, wx.EXPAND | wx.ALL, 4)
        right.SetSizer(right_sizer)

        pool = wx.Panel(self)
        pool.SetBackgroundColour(C_BG)
        pool_sizer = wx.BoxSizer(wx.VERTICAL)
        self.pool_list = wx.ListCtrl(pool, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        self.pool_list.InsertColumn(0, "脚本", width=190)
        self.pool_list.InsertColumn(1, "状态", width=80)
        self.pool_list.InsertColumn(2, "计划", width=56)
        self.pool_list.InsertColumn(3, "下次运行", width=140)
        self.pool_list.InsertColumn(4, "任务", width=60)
        self.pool_list.InsertColumn(5, "请求", width=60)
        self.pool_list.InsertColumn(6, "结果", width=60)
        self.pool_list.InsertColumn(7, "开始", width=150)
        pool_sizer.Add(self.pool_list, 1, wx.EXPAND | wx.ALL, 4)
        pool_btns = wx.BoxSizer(wx.HORIZONTAL)
        self.btn_pool_stop = wx.Button(pool, label="停止")
        self.btn_pool_log = wx.Button(pool, label="查看日志")
        self.btn_pool_clear = wx.Button(pool, label="清空历史")
        self.btn_pool_refresh = wx.Button(pool, label="刷新")
        for b in (self.btn_pool_stop, self.btn_pool_log, self.btn_pool_clear, self.btn_pool_refresh):
            b.SetBackgroundColour(C_BTN)
            b.SetForegroundColour(C_TEXT)
            pool_btns.Add(b, 0, wx.ALL, 4)
        pool_sizer.Add(pool_btns, 0, wx.EXPAND | wx.LEFT, 4)
        pool.SetSizer(pool_sizer)

        self.aui.AddPane(left, wx.aui.AuiPaneInfo().Name("scripts").Caption("脚本列表").Left()
                         .Layer(0).MinSize((100, 120)).BestSize((450, 420)).CloseButton(True)
                         .MaximizeButton(False).Floatable(False).Dockable(True))
        self.aui.AddPane(right, wx.aui.AuiPaneInfo().Name("detail").Caption("任务 / 日志").Center()
                         .Layer(0).MinSize((100, 120)).BestSize((450, 460)).CloseButton(True)
                         .MaximizeButton(False).Floatable(False).Dockable(True))
        self.aui.AddPane(pool, wx.aui.AuiPaneInfo().Name("pool").Caption("爬虫池")
                         .Bottom().Layer(1).MinSize((300, 180)).BestSize((620, 200))
                         .MaximizeButton(False).Floatable(False).Dockable(True))
        self.aui.AddPane(bar, wx.aui.AuiPaneInfo().Name("toolbar").CaptionVisible(False).PaneBorder(False)
                         .Gripper(False).Dockable(False).Floatable(False).Movable(False)
                         .CloseButton(False).MaximizeButton(False).Top().Layer(0).MinSize((-1, 44))
                         .BestSize((-1, 44)))
        self._build_pane_menu()
        self.aui.Update()
        self._apply_pane_split()
        self.Bind(wx.EVT_SIZE, self._on_resize_split)
        try:
            self.aui.Bind(wx.aui.EVT_AUI_RENDER, self._on_aui_render)
        except Exception:
            pass
        self._apply_pane_split()
        self.aui.Bind(wx.aui.EVT_AUI_PANE_CLOSE, self._on_pane_close)
        self._bind_pane_context()

        self.btn_run.Bind(wx.EVT_BUTTON, self.on_run)
        self.btn_run_params.Bind(wx.EVT_BUTTON, self.on_run_params)
        self.btn_stop.Bind(wx.EVT_BUTTON, self.on_stop)
        self.btn_refresh.Bind(wx.EVT_BUTTON, self.on_refresh)
        self.btn_open_dir.Bind(wx.EVT_BUTTON, lambda e: _open_path(cf.get_scripts_dir()))
        self.btn_open_edit.Bind(wx.EVT_BUTTON, self.on_open_editor)
        self.btn_task_detail.Bind(wx.EVT_BUTTON, self.on_task_detail)
        self.btn_export.Bind(wx.EVT_BUTTON, self.on_export)
        self.btn_send_links.Bind(wx.EVT_BUTTON, self.on_send_links)
        self.plan_btn.Bind(wx.EVT_BUTTON, self.on_plan)
        self.btn_import.Bind(wx.EVT_BUTTON, self.on_import)
        self.btn_cookie.Bind(wx.EVT_BUTTON, self.on_cookie)
        self.uninstall_btn.Bind(wx.EVT_BUTTON, self.on_uninstall)
        self.btn_pool_stop.Bind(wx.EVT_BUTTON, self.on_pool_stop)
        self.btn_pool_log.Bind(wx.EVT_BUTTON, self.on_pool_log)
        self.btn_pool_clear.Bind(wx.EVT_BUTTON, self.on_pool_clear)
        self.btn_pool_refresh.Bind(wx.EVT_BUTTON, self.on_pool_refresh)
        self.btn_panes.Bind(wx.EVT_BUTTON, self.on_panes_menu)
        self.pool_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_pool_log)
        self.pool_list.Bind(wx.EVT_LIST_ITEM_SELECTED, lambda e: self._update_button_states())
        self.script_list.Bind(wx.EVT_LIST_ITEM_SELECTED, self.on_select_script)
        self.script_list.Bind(wx.EVT_LIST_ITEM_ACTIVATED, self.on_activate_script)
        self.script_list.Bind(wx.EVT_LEFT_DOWN, self.on_left_down)
        self._update_button_states()

    def _build_pane_menu(self):
        self._pane_menu_ids = {}
        self._pane_menu = wx.Menu()
        for name, title in (("scripts", "脚本列表"), ("detail", "任务 / 日志"), ("pool", "爬虫池")):
            mid = wx.NewIdRef()
            self._pane_menu.Append(mid, f"显示/隐藏 {title}")
            self._pane_menu_ids[int(mid)] = name
            self.Bind(wx.EVT_MENU, self._on_toggle_pane, id=mid)
        self.Bind(wx.EVT_RIGHT_UP, self._on_pane_context)
        self.Bind(wx.EVT_CONTEXT_MENU, self._on_pane_context)

    def on_panes_menu(self, event):
        menu = wx.Menu()
        for name, title in (("scripts", "脚本列表"), ("detail", "任务 / 日志"), ("pool", "爬虫池")):
            pane = self.aui.GetPane(name)
            shown = bool(pane and pane.IsShown())
            mid = wx.NewIdRef()
            menu.Append(mid, f"{'隐藏' if shown else '显示'} {title}")
            self.Bind(wx.EVT_MENU, lambda e, n=name, s=shown: self.toggle_pane(n, not s), id=mid)
        self.PopupMenu(menu)
        menu.Destroy()
        event.Skip()

    def _on_pane_context(self, event):
        try:
            if hasattr(self, "_pane_menu"):
                self.PopupMenu(self._pane_menu)
        except Exception:
            pass

    def _bind_pane_context(self):
        targets = [self, self.script_list, self.task_list, self.log_text, self.pool_list]
        for pane in self.aui.GetAllPanes():
            w = pane.window
            if w is not None:
                targets.append(w)
                try:
                    targets.extend(w.GetChildren())
                except Exception:
                    pass
        for t in targets:
            try:
                t.Bind(wx.EVT_RIGHT_UP, self._on_pane_context)
                t.Bind(wx.EVT_CONTEXT_MENU, self._on_pane_context)
            except Exception:
                pass

    def _on_toggle_pane(self, event):
        eid = event.GetId()
        name = self._pane_menu_ids.get(int(eid))
        if not name:
            return
        pane = self.aui.GetPane(name)
        if pane is None:
            return
        pane.Show(not pane.IsShown())
        self.aui.Update()

    def _on_pane_close(self, event):
        try:
            event.GetPane().Show(False)
            self.aui.Update()
        except Exception:
            pass

    def _apply_pane_split(self, force=False):
        try:
            w = self.GetClientSize().width
            if w <= 0 and self.GetParent():
                w = self.GetParent().GetClientSize().width
            if w < 400:
                return
            left_w = max(100, int(w * 0.4))
            right_w = max(100, w - left_w - 8)
            a = self.aui.GetPane("scripts")
            b = self.aui.GetPane("detail")
            if not (a and b):
                return
            if getattr(self, "_user_sized", False) and not force:
                return
            cur_a = a.window.GetSize().width if a.window else 0
            cur_b = b.window.GetSize().width if b.window else 0
            if not force and abs(cur_a - left_w) <= 4 and abs(cur_b - right_w) <= 4:
                return
            self._in_split = True
            try:
                a.MinSize((left_w, 120))
                b.MinSize((right_w, 120))
                a.BestSize((left_w, 420))
                b.BestSize((right_w, 460))
                self.aui.Update()
                if a.window and abs(a.window.GetSize().width - left_w) > 4 and not getattr(self, "_user_sized", False):
                    a.Hide(); b.Hide(); self.aui.Update()
                    a.Show(True); b.Show(True); self.aui.Update()
                if a.window and w >= 400:
                    self._expected_left = a.window.GetSize().width
            finally:
                self._in_split = False
        except Exception:
            pass

    def _on_aui_render(self, event):
        event.Skip()
        try:
            if getattr(self, "_in_split", False):
                return
            a = self.aui.GetPane("scripts")
            b = self.aui.GetPane("detail")
            if not (a and b and a.IsShown() and b.IsShown() and a.window and b.window):
                return
            exp = getattr(self, "_expected_left", None)
            if exp is None:
                return
            cur = a.window.GetSize().width
            if abs(cur - exp) > 8:
                self._user_sized = True
        except Exception:
            pass

    def _on_resize_split(self, event):
        event.Skip()
        try:
            if not getattr(self, "_split_timer", None):
                self._split_timer = wx.Timer(self)
                self.Bind(wx.EVT_TIMER, self._on_split_timer, self._split_timer)
            if not self._split_timer.IsRunning():
                self._split_timer.StartOnce(250)
        except Exception:
            pass

    def _on_split_timer(self, event):
        self._apply_pane_split()

    def toggle_pane(self, name, show=None):
        pane = self.aui.GetPane(name)
        if pane is None:
            return
        pane.Show(bool(show) if show is not None else not pane.IsShown())
        self.aui.Update()

    def _apply_aui_colors(self):
        try:
            art = self.aui.GetArtProvider()
            art.SetColour(wx.aui.AUI_DOCKART_BACKGROUND_COLOUR, C_BAR)
            art.SetColour(wx.aui.AUI_DOCKART_SASH_COLOUR, C_LINE)
            art.SetColour(wx.aui.AUI_DOCKART_ACTIVE_CAPTION_COLOUR, C_PRIMARY)
            art.SetColour(wx.aui.AUI_DOCKART_INACTIVE_CAPTION_COLOUR, wx.Colour(235, 235, 235))
            art.SetColour(wx.aui.AUI_DOCKART_ACTIVE_CAPTION_TEXT_COLOUR, wx.Colour(255, 255, 255))
            art.SetColour(wx.aui.AUI_DOCKART_INACTIVE_CAPTION_TEXT_COLOUR, C_TEXT)
            art.SetColour(wx.aui.AUI_DOCKART_BORDER_COLOUR, C_LINE)
            art.SetColour(wx.aui.AUI_DOCKART_GRIPPER_COLOUR, C_LINE)
            art.SetMetric(wx.aui.AUI_DOCKART_CAPTION_SIZE, 24)
            art.SetMetric(wx.aui.AUI_DOCKART_PANE_BORDER_SIZE, 1)
            art.SetMetric(wx.aui.AUI_DOCKART_SASH_SIZE, 4)
        except Exception:
            pass

    def _sync_selection_from_list(self):
        if self.selected_script:
            return
        sel = self.script_list.GetFirstSelected()
        if sel < 0:
            return
        if sel < len(self.scripts):
            self.selected_script = self.scripts[sel]["id"]

    def _update_button_states(self):
        has_sel = bool(self.selected_script or self.script_list.GetFirstSelected() >= 0)
        running = self.selected_script in self.procs and (self.procs.get(self.selected_script) or {}).get("proc") is not None
        for b in (self.btn_run, self.btn_run_params, self.btn_stop, self.plan_btn, self.uninstall_btn,
                  self.btn_open_edit, self.btn_task_detail, self.btn_export, self.btn_send_links):
            if b is not None:
                try:
                    b.Enable(has_sel)
                except Exception:
                    pass
        try:
            self.btn_stop.Enable(bool(running))
        except Exception:
            pass
        pool_sel = self.pool_list.GetFirstSelected() >= 0 if hasattr(self, "pool_list") else False
        for b in (getattr(self, "btn_pool_stop", None), getattr(self, "btn_pool_log", None)):
            if b is not None:
                b.Enable(pool_sel)
        if hasattr(self, "btn_pool_clear"):
            self.btn_pool_clear.Enable(True)
        if hasattr(self, "btn_pool_refresh"):
            self.btn_pool_refresh.Enable(True)

    def on_activate_script(self, event):
        idx = event.GetIndex()
        if 0 <= idx < len(self.scripts):
            self.selected_script = self.scripts[idx]["id"]
            info = self.scripts[idx]
            params_def = info.get("params") or []
            if params_def:
                self.on_run_params(event)
            else:
                self.start_script(self.selected_script, {}, trigger="manual")

    def on_left_down(self, event):
        pos = event.GetPosition()
        idx, flags = self.script_list.HitTest(pos)
        if idx >= 0 and flags & wx.LIST_HITTEST_ONITEMICON:
            sid = self.scripts[idx]["id"] if idx < len(self.scripts) else None
            if sid:
                val = not self.script_list.is_enabled(sid)
                self.script_list.set_enabled(sid, val)
                sched = self.scripts[idx].get("schedule")
                if sched:
                    self.store.set_schedule_state(sid, val)
                self._render_rows()
                return
        event.Skip()

    def on_pool_refresh(self, event):
        self.update_pool()
        self._append_live_log(self.selected_script or "", "")

    def on_pool_stop(self, event):
        sel = self.pool_list.GetFirstSelected()
        if sel < 0:
            wx.MessageBox("请先选择一个正在运行的爬虫", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        sid = self._pool_sid(sel)
        self._stop_script_by_id(sid)

    def on_pool_log(self, event):
        sel = self.pool_list.GetFirstSelected()
        if sel < 0:
            wx.MessageBox("请先选择一个爬虫", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        sid = self._pool_sid(sel)
        self.select_script(sid)
        self.load_log()

    def on_pool_clear(self, event):
        if wx.MessageBox("确认清空任务历史？", "确认", wx.YES_NO | wx.ICON_WARNING) == wx.YES:
            self.store.clear_tasks()
            self.update_pool()

    def _pool_sid(self, sel):
        i = self.pool_list.GetItemData(sel)
        return getattr(self, "pool_sids", {}).get(i, "")

    def _stop_script_by_id(self, sid):
        entry = self.procs.get(sid)
        if not entry or entry.get("proc") is None:
            return
        entry["stop"] = True
        try:
            entry["proc"].terminate()
        except Exception:
            try:
                entry["proc"].kill()
            except Exception:
                pass
        self.script_list.set_status(sid, "停止中")
        self._render_rows()

    def select_script(self, sid):
        for i, s in enumerate(self.scripts):
            if s["id"] == sid:
                self.script_list.Select(i)
                class _Ev:
                    def GetIndex(self_inner):
                        return i
                self.on_select_script(_Ev())
                break

    def _pool_rows(self):
        rows = []
        for s in self.scripts:
            sid = s["id"]
            proc = self.procs.get(sid, {}).get("proc")
            running = proc is not None and proc.poll() is None
            sched = s.get("schedule") or {}
            planned = bool(sched.get("enabled"))
            if not (running or planned):
                continue
            latest = None
            try:
                ts = self.store.get_tasks(sid, 1)
                latest = ts[0] if ts else None
            except Exception:
                latest = None
            if running:
                state = "运行中"
            elif latest and latest.get("status") == "error":
                state = "上次失败"
            elif latest and latest.get("status") == "done":
                state = "已完成"
            elif latest and latest.get("status") == "stopped":
                state = "已停止"
            else:
                state = "空闲"
            rows.append({
                "sid": sid,
                "cells": [
                    s.get("title") or sid,
                    state,
                    "计划" if planned else "-",
                    sched.get("next_run", "") if planned else "",
                    f"#{latest['id']}" if latest else "-",
                    str(latest.get("request_count") or 0) if latest else "0",
                    str(latest.get("result_count") or 0) if latest else "0",
                    (latest.get("started_at") or "") if latest else "",
                ],
                "running": running,
            })
        rows.sort(key=lambda r: (0 if r["running"] else 1, r["sid"]))
        return rows

    def _color_pool_rows(self, rows):
        lc = self.pool_list
        for i, r in enumerate(rows):
            state = r["cells"][1] if len(r["cells"]) > 1 else ""
            col = C_OK if state == "运行中" else (C_ERR if state == "上次失败" else C_IDLE)
            try:
                if lc.GetItemText(i, 1) == state:
                    lc.SetItemTextColour(i, col)
            except Exception:
                pass

    def update_pool(self):
        if not hasattr(self, "pool_list"):
            return
        rows = self._pool_rows()
        lc = self.pool_list
        sig = [(r["sid"], tuple(r["cells"]), r["running"]) for r in rows]
        if sig == getattr(self, "_pool_sig", None):
            return
        self._pool_sig = sig
        sel = self._pool_selected_sid()
        old_count = lc.GetItemCount()
        for i, r in enumerate(rows):
            if i >= old_count:
                idx = lc.InsertItem(i, r["cells"][0])
            else:
                idx = i
                if lc.GetItemText(i, 0) != r["cells"][0]:
                    lc.SetItem(i, 0, r["cells"][0])
            for c, val in enumerate(r["cells"]):
                if c == 0:
                    continue
                if lc.GetItemText(i, c) != val:
                    lc.SetItem(i, c, val)
            lc.SetItemData(i, i)
            self.pool_sids = getattr(self, "pool_sids", {})
            self.pool_sids[i] = r["sid"]
        for i in range(lc.GetItemCount() - 1, len(rows) - 1, -1):
            lc.DeleteItem(i)
        if sel:
            for i, r in enumerate(rows):
                if r["sid"] == sel:
                    lc.Select(i)
                    break
        active = sum(1 for r in rows if r["running"])
        self._color_pool_rows(rows)
        self._last_pool_summary = f"运行中 {active} 个  列表 {len(rows)} 个  空闲 {len(self.scripts) - active} 个"

    def _pool_selected_sid(self):
        if not hasattr(self, "pool_list"):
            return ""
        sel = self.pool_list.GetFirstSelected()
        if sel < 0:
            return ""
        return self._pool_sid(sel)

    def _on_pool_timer(self, event):
        self.update_pool()
        self._pool_timer.StartOnce(3000)

    def _refresh_pool_timer(self):
        try:
            self.update_pool()
        except Exception:
            pass
        try:
            self._pool_timer.StartOnce(3000)
        except Exception:
            pass

    def refresh_scripts(self):
        keep_sel = self.selected_script
        enabled_map = self.store.get_enabled_scripts()
        schedules = {s["script"]: s for s in self.store.get_schedules()}
        out_cfg = {}
        cfg_path = os.path.join(cf.get_crawl_dir(), "output_config.json")
        try:
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as f:
                    out_cfg = json.load(f) or {}
        except Exception:
            out_cfg = {}
        self.scripts = []
        for info in cf.list_scripts():
            sid = info["id"]
            info["schedule"] = schedules.get(sid)
            info["output_config"] = out_cfg.get(sid) or {}
            self.scripts.append(info)
        self.script_list._enabled = {s["id"]: enabled_map.get(s["id"], True) for s in self.scripts}
        if keep_sel and not any(s["id"] == keep_sel for s in self.scripts):
            keep_sel = None
        self.selected_script = keep_sel
        self._render_rows()
        self.update_pool()
        self._update_button_states()
        self.info_label.SetLabel(f"脚本目录: {cf.get_scripts_dir()}   共 {len(self.scripts)} 个脚本")

    def _render_rows(self):
        before = self.selected_script
        if not before:
            sel = self.script_list.GetFirstSelected()
            if 0 <= sel < len(self.scripts):
                before = self.scripts[sel]["id"]
        self.script_list.set_rows(self.scripts, before)

    def on_refresh(self, event):
        self.refresh_scripts()

    def on_select_script(self, event):
        idx = event.GetIndex()
        if idx < 0 or idx >= len(self.scripts):
            return
        info = self.scripts[idx]
        self.selected_script = info["id"]
        self.title_label.SetLabel(info.get("title") or info["id"])
        desc = info.get("description") or "无描述"
        if info.get("error"):
            desc = f"加载错误: {info['error']}"
        self.desc_label.SetLabel(desc)
        self.desc_label.Wrap(600)
        self._update_button_states()
        rules = info.get("rules") or []
        rule_txt = "、".join(f"{r['type']}({r['callback']})" for r in rules) if rules else "无规则"
        doms = ",".join(info.get("domains") or [])
        self.meta_label.SetLabel(f"版本 {info.get('version') or '-'}   目标域 {doms or '-'}   规则: {rule_txt}")
        self.load_tasks()
        self.load_log()

    def load_tasks(self):
        self.task_list.DeleteAllItems()
        if not self.selected_script:
            return
        for i, t in enumerate(self.store.get_tasks(self.selected_script, 50)):
            idx = self.task_list.InsertItem(i, str(t["id"]))
            self.task_list.SetItem(idx, 1, STATUS_TEXT.get(t["status"], t["status"]))
            self.task_list.SetItem(idx, 2, t.get("trigger") or "")
            self.task_list.SetItem(idx, 3, t.get("started_at") or "")
            self.task_list.SetItem(idx, 4, str(t.get("request_count") or 0))
            self.task_list.SetItem(idx, 5, str(t.get("result_count") or 0))
            self.task_list.SetItemData(idx, t["id"])

    def _latest_task(self):
        if not self.selected_script:
            return None
        tasks = self.store.get_tasks(self.selected_script, 1)
        return tasks[0] if tasks else None

    def load_summary(self):
        task = self._latest_task()
        if task:
            self.info_label.SetLabel(
                f"任务 #{task['id']} {STATUS_TEXT.get(task['status'], task['status'])} "
                f"请求 {task.get('request_count') or 0} 结果 {task.get('result_count') or 0}")
        else:
            self.info_label.SetLabel("")

    def load_log(self):
        self.log_text.Clear()
        task = self._latest_task()
        if not task or not task.get("log_file"):
            return
        path = task["log_file"]
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()[-500:]
                self.log_text.SetValue("".join(lines))
                self.log_text.ShowPosition(self.log_text.GetLastPosition())
            except Exception:
                pass

    def _find_script(self, sid):
        for s in self.scripts:
            if s["id"] == sid:
                return s
        return None

    def _log_path(self, sid):
        d = os.path.join(cf.get_crawl_dir(), "logs", sid)
        os.makedirs(d, exist_ok=True)
        return os.path.join(d, time.strftime("%Y%m%d_%H%M%S") + ".log")

    def on_run(self, event):
        self._sync_selection_from_list()
        self.start_script(self.selected_script, {}, trigger="manual")

    def on_run_params(self, event):
        self._sync_selection_from_list()
        if not self.selected_script:
            wx.MessageBox("请先选择脚本", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        info = self._find_script(self.selected_script)
        params = self._ask_params(info)
        if params is None:
            return
        self.store.save_params(self.selected_script, params)
        self.start_script(self.selected_script, params, trigger="manual")

    def _ask_params(self, info):
        params_def = (info or {}).get("params") or []
        saved = self.store.get_saved_params(info["id"])
        if not params_def:
            return {}
        dlg = wx.Dialog(self, title="运行参数")
        panel = wx.Panel(dlg)
        sizer = wx.BoxSizer(wx.VERTICAL)
        grid = wx.FlexGridSizer(cols=2, vgap=6, hgap=8)
        grid.AddGrowableCol(1, 1)
        ctrls = {}
        for p in params_def:
            name = p.get("name")
            label = p.get("label") or name
            default = saved.get(name, p.get("default", ""))
            grid.Add(wx.StaticText(panel, label=label), 0, wx.ALIGN_CENTER_VERTICAL)
            if p.get("type") == "bool":
                c = wx.CheckBox(panel)
                c.SetValue(bool(default))
            else:
                style = wx.TE_MULTILINE if p.get("multiline") else 0
                c = wx.TextCtrl(panel, style=style)
                if style:
                    c.SetMinSize((320, 72))
                c.SetValue(str(default if default is not None else ""))
            ctrls[name] = (c, p)
            grid.Add(c, 1, wx.EXPAND)
        sizer.Add(grid, 1, wx.EXPAND | wx.ALL, 10)
        btns = wx.BoxSizer(wx.HORIZONTAL)
        btns.AddStretchSpacer(1)
        btns.Add(wx.Button(panel, wx.ID_OK, label="确定"), 0, wx.ALL, 4)
        btns.Add(wx.Button(panel, wx.ID_CANCEL, label="取消"), 0, wx.ALL, 4)
        sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 4)
        panel.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        dlg.SetSizer(outer)
        dlg.Fit()
        dlg.CenterOnParent()
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return None
        values = {}
        for name, (c, p) in ctrls.items():
            if p.get("type") == "bool":
                values[name] = c.GetValue()
            elif p.get("type") in ("int", "number"):
                try:
                    values[name] = int(c.GetValue())
                except ValueError:
                    values[name] = c.GetValue()
            else:
                values[name] = c.GetValue()
                if p.get("required") and not values[name]:
                    wx.MessageBox(f"{p.get('label') or name} 不能为空", "提示", wx.OK | wx.ICON_WARNING)
                    dlg.Destroy()
                    return None
        dlg.Destroy()
        return values

    def start_script(self, sid, params, trigger="manual", dialog_notify=True):
        if not sid:
            wx.MessageBox("请先选择脚本", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        info = self._find_script(sid)
        if not info:
            return
        if info.get("error"):
            wx.MessageBox(f"脚本加载错误: {info['error']}", "错误", wx.OK | wx.ICON_ERROR)
            return
        proc_info = self.procs.get(sid)
        if proc_info and proc_info.get("proc") is not None and proc_info["proc"].poll() is None:
            wx.MessageBox("脚本正在运行", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        info = self._with_output_config(info, sid)
        self._apply_site_headers(info)
        script_path = info["path"]
        log_file = self._log_path(sid)
        task_id = self.store.create_task(sid, info.get("spider", ""), trigger=trigger, params=params, log_file=log_file)
        bootstrap = (
            "import sys; sys.path.insert(0, r'" + self._base_dir() + "'); "
            "import CrawlRunner; sys.exit(CrawlRunner.main())"
        )
        auto = self._resolve_auto(info, params or {})
        cmd = [
            sys.executable, "-c", bootstrap,
            "--script", script_path, "--script-id", sid, "--task-id", str(task_id),
            "--params", json.dumps(params or {}, ensure_ascii=False),
            "--config", json.dumps(self._script_config(info), ensure_ascii=False),
            "--trigger", trigger, "--db", self.store.db_path, "--log-file", log_file,
        ]
        try:
            kwargs = {"stdout": subprocess.PIPE, "stderr": subprocess.STDOUT, "stdin": subprocess.DEVNULL,
                      "cwd": self._base_dir(), "env": dict(os.environ, PYTHONIOENCODING="utf-8",
                                                           PYTHONUTF8="1")}
            if os.name == "nt":
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            else:
                kwargs["start_new_session"] = True
            proc = subprocess.Popen(cmd, **kwargs)
        except Exception as e:
            self.store.update_task(task_id, status="error", finished_at=datetime.now().isoformat(timespec="seconds"),
                                   error=f"启动失败: {e}")
            wx.MessageBox(f"启动失败: {e}", "错误", wx.OK | wx.ICON_ERROR)
            return
        self.procs[sid] = {"proc": proc, "task_id": task_id, "stop": False, "dialog": dialog_notify,
                           "auto": auto, "params": params or {}}
        self.auto_links[sid] = []
        self.auto_titles[sid] = {}
        self.auto_done.discard(sid)
        self.script_list.set_status(sid, "运行中")
        self._render_rows()
        self.update_pool()
        if self.selected_script == sid:
            self.load_summary()
            self.load_log()
        threading.Thread(target=self._watch_proc, args=(sid, task_id, proc), daemon=True).start()

    def _resolve_auto(self, info, params):
        cfg = self._script_config(info)
        out = {}
        for key in ("auto_download", "download_threads", "download_folder", "chunk_size"):
            val = cfg.get(key)
            if isinstance(val, str) and val.startswith("<<"):
                name = val.strip("<>")
                val = (params or {}).get(name, cfg.get(key + "_default"))
            out[key] = val
        return out

    def _base_dir(self):
        return os.path.dirname(os.path.abspath(__file__))

    def _script_config(self, info):
        cfg = dict(info.get("crawl_config") or {})
        for k, v in (info.get("output_config") or {}).items():
            if v is not None:
                cfg[k] = v
        return cfg

    def _load_output_config(self, sid):
        cfg_path = os.path.join(cf.get_crawl_dir(), "output_config.json")
        try:
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as f:
                    return (json.load(f) or {}).get(sid) or {}
        except Exception:
            pass
        return {}

    def _with_output_config(self, info, sid):
        info = dict(info)
        out_cfg = self._load_output_config(sid)
        if not out_cfg:
            info["output_config"] = {}
            return info
        merged = dict(info.get("crawl_config") or {})
        for k, v in (out_cfg or {}).items():
            merged[k] = v
        info["crawl_config"] = merged
        info["output_config"] = out_cfg
        return info

    def _apply_site_headers(self, info):
        domains = list(info.get("domains") or [])
        for d in info.get("download_domains") or []:
            if isinstance(d, str) and d and d not in domains:
                domains.append(d)
        cfg = info.get("crawl_config") or {}
        referer = (cfg.get("headers") or {}).get("Referer")
        if not referer:
            return
        try:
            import SiteHeaders
            data = SiteHeaders._load_data()
            rules = data.get("rules") or []
            own = f"爬虫:{info.get('id')}"
            buckets = {}
            stored = next((r.get("_referers") for r in rules if r.get("name") == own), None) or {}
            buckets.update(stored)
            for d in domains:
                if d:
                    buckets[d] = referer
            by_ref = {}
            for d, ref in buckets.items():
                by_ref.setdefault(ref, []).append(d)
            base = [r for r in rules if not str(r.get("name", "")).startswith(("爬虫:", "爬虫头:"))]
            for ref, doms in by_ref.items():
                base.append(SiteHeaders.new_rule(name="爬虫头: " + ref, domain=",".join(doms),
                                                 headers=[{"key": "Referer", "value": ref}]))
            base.append({"name": own, "enabled": True, "domain": "", "headers": [], "cookie": "",
                         "_referers": buckets})
            data["rules"] = base
            SiteHeaders.save_data(data)
        except Exception as e:
            print(f"写入站点请求头失败: {e}", flush=True)

    def _watch_proc(self, sid, task_id, proc):
        try:
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith("@@EVENT@@"):
                    try:
                        ev = json.loads(line[len("@@EVENT@@"):])
                    except Exception:
                        continue
                    wx.CallAfter(self._on_runner_event, sid, ev)
                elif line:
                    wx.CallAfter(self._append_live_log, sid, line)
        except Exception as e:
            wx.CallAfter(self._append_live_log, sid, f"读取输出失败: {e}")
        finally:
            try:
                proc.stdout.close()
            except Exception:
                pass
        code = proc.wait()
        wx.CallAfter(self._on_proc_exit, sid, task_id, proc, code)

    def _on_runner_event(self, sid, ev):
        et = ev.get("type")
        if et == "status":
            self.script_list.set_status(sid, "运行中")
            if self.selected_script == sid:
                self.info_label.SetLabel(
                    f"任务 #{ev.get('task_id', '')} {STATUS_TEXT.get(ev.get('status', ''), '')} "
                    f"请求 {ev.get('requests', 0)} 结果 {ev.get('results', 0)} 链接 {ev.get('links', 0)}")
        elif et == "result":
            if ev.get("kind") == "link" and ev.get("url"):
                self.auto_links.setdefault(sid, []).append(ev["url"])
                self.auto_titles.setdefault(sid, {})[ev["url"]] = ev.get("title") or ""
        elif et in ("started",):
            self._append_live_log(sid, "任务 #%s 开始" % ev.get("task_id", ""))
        elif et == "finished":
            self._append_live_log(sid, "任务结束，检查自动下载")
            self._maybe_auto_download(sid)

    def _append_live_log(self, sid, line):
        try:
            if wx.IsMainThread():
                self._append_live_log_ui(sid, line)
            else:
                wx.CallAfter(self._append_live_log_ui, sid, line)
        except Exception:
            pass

    def _maybe_auto_download(self, sid):
        entry = self.procs.get(sid)
        if not entry or sid in self.auto_done:
            return
        auto = entry.get("auto") or {}
        self._append_live_log(sid, f"自动下载配置: {auto}")
        if not auto.get("auto_download"):
            self._append_live_log(sid, "自动下载未启用，链接可在任务详情中手动送入下载")
            return
        links = list(dict.fromkeys(self.auto_links.get(sid, [])))
        self._append_live_log(sid, f"已收集链接 {len(links)} 条")
        if not links:
            self._append_live_log(sid, "未抓到可下载链接，跳过自动下载")
            return
        self.auto_done.add(sid)
        self._append_live_log(sid, f"开始自动下载 {len(links)} 个链接")
        params = entry.get("params") or {}
        info = self._find_script(sid) or {}
        threads = auto.get("download_threads") or 4
        try:
            threads = max(1, int(threads))
        except Exception:
            threads = 4
        folder = auto.get("download_folder") or f"{info.get('id') or sid}_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        script_cfg = dict(info.get("crawl_config") or {})
        titles = self.auto_titles.get(sid) or {}
        self._dispatch_download(links, folder, threads,
                                merge_m4s=bool(script_cfg.get("merge_m4s", True)),
                                delete_source=bool(script_cfg.get("delete_source_after_merge", False)),
                                titles=titles)
        self._save_download_links(sid, links)

    def _save_download_links(self, sid, links):
        try:
            path = os.path.join(cf.get_crawl_dir(), "download_links.json")
            data = {}
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            existing = list(data.get(sid) or [])
            for u in links:
                if u not in existing:
                    existing.append(u)
            data[sid] = existing[-500:]
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def _start_merge_watcher(self, directory, expected, delete_source=False):
        try:
            import CrawlFfmpeg
            CrawlFfmpeg.start_watcher(
                directory, expected=expected, timeout=3600,
                delete_source=delete_source,
                on_log=lambda m: wx.CallAfter(self._append_live_log, self.selected_script or "", m),
                on_done=lambda files: None)
        except Exception as e:
            self._append_live_log(self.selected_script or "", f"启动合并失败: {e}")

    def _dispatch_download(self, urls, folder_name, thread_count, merge_m4s=True, delete_source=False, titles=None):
        try:
            import BatchDownload
        except Exception as e:
            self._append_live_log(self.selected_script or "", f"下载模块加载失败: {e}")
            return
        try:
            download_dir = BatchDownload.get_download_dir()
        except Exception:
            download_dir = os.path.join(os.getcwd(), "downloads")
        try:
            parent = self.GetTopLevelParent()
        except Exception:
            parent = self
        titles = titles or {}
        items = [{"url": u, "filename": titles.get(u, "")} for u in urls]
        setattr(parent, "download_items", items)
        self._append_live_log(self.selected_script or "",
                              f"下载窗口: 目录 {os.path.join(download_dir, str(folder_name))} 线程 {thread_count} 链接 {len(urls)}")
        try:
            BatchDownload.create_download_window(
                parent, urls, thread_count, "", download_dir, str(folder_name),
                chunk_size=1024 * 1024)
        except Exception as e:
            self._append_live_log(self.selected_script or "", f"启动下载失败: {e}")
        if merge_m4s and any(u.lower().split("?")[0].endswith(".m4s") for u in urls):
            folder_path = os.path.join(download_dir, str(folder_name))
            self._append_live_log(self.selected_script or "",
                                  f"下载完成后用 ffmpeg 合并" + ("（并删除原文件）" if delete_source else "") + f": {folder_path}")
            self._start_merge_watcher(folder_path, expected=len(urls), delete_source=delete_source)
        elif any(u.lower().split("?")[0].endswith(".m4s") for u in urls):
            self._append_live_log(self.selected_script or "", "已关闭自动合并，仅下载 m4s 流文件")

    def _append_live_log_ui(self, sid, line):
        if self.selected_script and self.selected_script == sid:
            self.log_text.AppendText(line + "\n")
            self.log_text.ShowPosition(self.log_text.GetLastPosition())

    def _on_proc_exit(self, sid, task_id, proc, code):
        entry = self.procs.get(sid)
        stopped = bool(entry and entry.get("stop"))
        if stopped:
            self.store.update_task(task_id, status="stopped",
                                   finished_at=datetime.now().isoformat(timespec="seconds"), error="用户停止")
        elif code != 0:
            self.store.update_task(task_id, status="error", error=f"进程退出码 {code}",
                                   finished_at=datetime.now().isoformat(timespec="seconds"))
        self.procs.pop(sid, None)
        self.script_list.set_status(sid, "已停止" if stopped else "空闲")
        self.update_pool()
        self._render_rows()
        if self.selected_script == sid:
            self.load_tasks()
            self.load_summary()
            self.load_log()
        dialog_notify = entry.get("dialog", True) if entry else True
        if code != 0 and not stopped and dialog_notify:
            try:
                wx.MessageBox(f"脚本执行失败，退出码 {code}", "运行结果", wx.OK | wx.ICON_WARNING)
            except Exception:
                pass

    def on_stop(self, event):
        self._sync_selection_from_list()
        sid = self.selected_script
        if not sid:
            return
        entry = self.procs.get(sid)
        if not entry or entry.get("proc") is None:
            return
        entry["stop"] = True
        proc = entry["proc"]
        try:
            if os.name == "nt":
                proc.terminate()
            else:
                proc.terminate()
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        self.script_list.set_status(sid, "停止中")
        self._render_rows()

    def on_open_editor(self, event):
        self._sync_selection_from_list()
        info = self._find_script(self.selected_script)
        if not info:
            return
        _open_path(info["path"])

    def on_task_detail(self, event):
        self._sync_selection_from_list()
        sel = self.task_list.GetFirstSelected()
        if sel < 0:
            wx.MessageBox("请先选择任务", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        task_id = self.task_list.GetItemData(sel)
        TaskDetailDialog(self, task_id).ShowModal()

    def on_export(self, event):
        self._sync_selection_from_list()
        sel = self.task_list.GetFirstSelected()
        if sel < 0:
            wx.MessageBox("请先选择任务", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        task_id = self.task_list.GetItemData(sel)
        rows = self.store.get_results(task_id)
        dlg = wx.FileDialog(self, "导出结果", wildcard="JSON 文件 (*.json)|*.json", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
        if dlg.ShowModal() == wx.ID_OK:
            path = dlg.GetPath()
            with open(path, "w", encoding="utf-8") as f:
                json.dump([r["data"] for r in rows], f, ensure_ascii=False, indent=2)
            wx.MessageBox(f"已导出 {len(rows)} 条", "完成", wx.OK | wx.ICON_INFORMATION)
        dlg.Destroy()

    def on_send_links(self, event):
        self._sync_selection_from_list()
        sel = self.task_list.GetFirstSelected()
        if sel < 0:
            wx.MessageBox("请先选择任务", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        task_id = self.task_list.GetItemData(sel)
        urls = [r["url"] for r in self.store.get_results(task_id, kind="link") if r.get("url")]
        if not urls:
            wx.MessageBox("该任务没有下载链接", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        self._send_links_to_analyze(urls)

    def _send_links_to_analyze(self, urls):
        import analyze
        frame = _find_analyze_frame()
        if frame is None:
            result = {"title": "爬虫链接", "links": urls, "images": [], "text": "", "source": "", "url": ""}
            analyze._show_analyze_result(result, "", None, False)
            return
        try:
            frame.add_crawl_links(urls)
            wx.MessageBox(f"已添加 {len(urls)} 条链接到网页筛选", "完成", wx.OK | wx.ICON_INFORMATION)
        except Exception as e:
            wx.MessageBox(f"发送失败: {e}", "错误", wx.OK | wx.ICON_ERROR)

    def current_script_cfg(self):
        info = self._find_script(self.selected_script) if self.selected_script else None
        cfg = dict((info or {}).get("crawl_config") or {})
        cfg.update((info or {}).get("output_config") or {})
        return cfg

    def on_import(self, event):
        dlg = wx.FileDialog(self, "选择爬虫脚本", wildcard="Python 脚本 (*.py)|*.py", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST)
        if dlg.ShowModal() == wx.ID_OK:
            self.install_script_file(dlg.GetPath())
        dlg.Destroy()

    def install_script_file(self, path):
        try:
            cf.install_script(path)
            msg = f"已导入脚本: {os.path.basename(path)}"
        except FileExistsError as e:
            if wx.MessageBox(f"{e}，是否覆盖？", "确认", wx.YES_NO | wx.ICON_QUESTION) == wx.YES:
                try:
                    dest = os.path.join(cf.get_scripts_dir(), os.path.basename(path))
                    import shutil
                    shutil.copy2(path, dest)
                    if cf.script_meta(dest).get("error"):
                        os.remove(dest)
                        raise ValueError(cf.script_meta(dest).get("error"))
                    msg = f"已覆盖脚本: {os.path.basename(path)}"
                except Exception as e2:
                    wx.MessageBox(f"覆盖失败: {e2}", "错误", wx.OK | wx.ICON_ERROR)
                    return
            else:
                return
        except Exception as e:
            wx.MessageBox(f"导入失败: {e}", "错误", wx.OK | wx.ICON_ERROR)
            return
        self.refresh_scripts()
        wx.MessageBox(msg, "完成", wx.OK | wx.ICON_INFORMATION)

    def on_uninstall(self, event):
        self._sync_selection_from_list()
        if not self.selected_script:
            wx.MessageBox("请先选择脚本", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        sid = self.selected_script
        if wx.MessageBox(f"确认卸载脚本 {sid}？", "确认", wx.YES_NO | wx.ICON_WARNING) != wx.YES:
            return
        try:
            cf.uninstall_script(sid)
        except Exception as e:
            wx.MessageBox(f"卸载失败: {e}", "错误", wx.OK | wx.ICON_ERROR)
            return
        self.store.delete_schedule(sid)
        self.selected_script = None
        self.title_label.SetLabel("请选择脚本")
        self.desc_label.SetLabel("")
        self.meta_label.SetLabel("")
        self.load_tasks()
        self.log_text.Clear()
        self.refresh_scripts()

    def on_cookie(self, event):
        CookieDialog(self, self.store).ShowModal()

    def on_plan(self, event):
        self._sync_selection_from_list()
        if not self.selected_script:
            wx.MessageBox("请先选择脚本", "提示", wx.OK | wx.ICON_INFORMATION)
            return
        sched = self.store.get_schedule(self.selected_script)
        dlg = PlanDialog(self, self.selected_script, sched, self.store)
        if dlg.ShowModal() == wx.ID_OK:
            self.refresh_scripts()
            self._append_live_log(self.selected_script, "计划已保存")

    def _install_preset_schedules(self):
        path = os.path.join(cf.get_scripts_dir(), "presets.json")
        if not os.path.isfile(path):
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                presets = json.load(f) or {}
        except Exception:
            return
        if not isinstance(presets, dict):
            return
        installed = {os.path.splitext(fn)[0] for fn in os.listdir(cf.get_scripts_dir()) if fn.endswith(".py")}
        for sid, item in presets.items():
            if not isinstance(item, dict) or sid not in installed:
                continue
            existing = self.store.get_schedule(sid)
            if existing:
                if not existing.get("next_run") and existing.get("enabled"):
                    nr = cs.compute_next_run(existing, datetime.now())
                    self.store.save_schedule(sid, existing.get("kind", "interval"), existing.get("interval_secs", 0),
                                             existing.get("time_of_day", "03:00"), existing.get("weekdays", "1,2,3,4,5,6,7"),
                                             existing.get("cron", ""), existing.get("params") or {},
                                             bool(existing.get("enabled")), nr)
                continue
            kind = item.get("kind", "interval")
            interval = int(item.get("interval_secs") or 0)
            tod = item.get("time_of_day", "03:00")
            weekdays = item.get("weekdays", "1,2,3,4,5,6,7")
            cron = item.get("cron", "")
            sched = {"kind": kind, "interval_secs": interval, "time_of_day": tod, "weekdays": weekdays, "cron": cron}
            if kind == "interval" and interval <= 0:
                interval = 3600
            nr = cs.compute_next_run(sched, datetime.now())
            if not nr:
                continue
            self.store.save_schedule(sid, kind, interval, tod, weekdays, cron, item.get("params") or {},
                                     bool(item.get("enabled", True)), nr)

    def start_scheduler(self):
        def loop():
            while True:
                try:
                    self._tick()
                except Exception:
                    pass
                time.sleep(15)

        t = threading.Thread(target=loop, name="crawl-scheduler", daemon=True)
        t.start()

    def _tick(self):
        schedules = self.store.get_schedules()
        now = datetime.now().isoformat(timespec="seconds")
        for s in schedules:
            if not s.get("enabled"):
                continue
            nr = s.get("next_run")
            if nr and nr <= now:
                next_run = cs.compute_next_run(s)
                self.store.save_schedule(
                    s["script"], s["kind"], s.get("interval_secs", 0), s.get("time_of_day", "03:00"),
                    s.get("weekdays", "1,2,3,4,5,6,7"), s.get("cron", ""), s.get("params") or {},
                    bool(s.get("enabled")), next_run)
                wx.CallAfter(self._trigger_schedule, s)

    def _trigger_schedule(self, s):
        self.start_script(s["script"], s.get("params") or {}, trigger="schedule", dialog_notify=False)
        self.refresh_scripts()


class ScriptDropTarget(wx.FileDropTarget):
    def __init__(self, panel):
        super().__init__()
        self.panel = panel

    def OnDropFiles(self, x, y, filenames):
        ok = 0
        errors = []
        for fn in filenames:
            if not fn.lower().endswith(".py"):
                errors.append(f"{os.path.basename(fn)}: 仅支持 .py")
                continue
            try:
                cf.install_script(fn)
                ok += 1
            except Exception as e:
                errors.append(f"{os.path.basename(fn)}: {e}")
        self.panel.refresh_scripts()
        if ok:
            wx.MessageBox(f"已导入 {ok} 个脚本" + (("\n" + "\n".join(errors)) if errors else ""), "完成", wx.OK | wx.ICON_INFORMATION)
        elif errors:
            wx.MessageBox("\n".join(errors), "导入失败", wx.OK | wx.ICON_ERROR)
        return True


class CookieDialog(wx.Dialog):
    def __init__(self, parent, store):
        super().__init__(parent, title="Cookie 管理", size=(640, 420))
        self.store = store
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.list_ctrl = wx.ListCtrl(self, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        for i, col in enumerate(("域名", "名称", "值", "路径", "过期")):
            self.list_ctrl.InsertColumn(i, col, width=(170 if i == 0 else 110))
        sizer.Add(self.list_ctrl, 1, wx.EXPAND | wx.ALL, 8)
        btns = wx.BoxSizer(wx.HORIZONTAL)
        for label, cb in (("导入", self.on_import), ("导出", self.on_export), ("清空", self.on_clear)):
            b = wx.Button(self, label=label)
            b.Bind(wx.EVT_BUTTON, cb)
            btns.Add(b, 0, wx.ALL, 4)
        btns.AddStretchSpacer(1)
        btns.Add(wx.Button(self, wx.ID_CANCEL, label="关闭"), 0, wx.ALL, 4)
        sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 8)
        self.SetSizer(sizer)
        self.CenterOnParent()
        self.reload()

    def reload(self):
        self.list_ctrl.DeleteAllItems()
        for i, c in enumerate(self.store.export_cookies()):
            idx = self.list_ctrl.InsertItem(i, c.get("domain", ""))
            self.list_ctrl.SetItem(idx, 1, c.get("name", ""))
            self.list_ctrl.SetItem(idx, 2, str(c.get("value", "")))
            self.list_ctrl.SetItem(idx, 3, c.get("path", "/"))
            self.list_ctrl.SetItem(idx, 4, str(c.get("expires", "")))

    def on_import(self, event):
        dlg = wx.FileDialog(self, "导入 Cookie", wildcard="JSON 文件 (*.json)|*.json", style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        path = dlg.GetPath()
        dlg.Destroy()
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            items = data.get("cookies", data) if isinstance(data, dict) else data
            n = self.store.import_cookies(items)
            self.reload()
            wx.MessageBox(f"已导入 {n} 条 Cookie", "完成", wx.OK | wx.ICON_INFORMATION)
        except Exception as e:
            wx.MessageBox(f"导入失败: {e}", "错误", wx.OK | wx.ICON_ERROR)

    def on_export(self, event):
        dlg = wx.FileDialog(self, "导出 Cookie", wildcard="JSON 文件 (*.json)|*.json", style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT)
        if dlg.ShowModal() != wx.ID_OK:
            dlg.Destroy()
            return
        path = dlg.GetPath()
        dlg.Destroy()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(self.store.export_cookies(), f, ensure_ascii=False, indent=1)
            wx.MessageBox("导出完成", "完成", wx.OK | wx.ICON_INFORMATION)
        except Exception as e:
            wx.MessageBox(f"导出失败: {e}", "错误", wx.OK | wx.ICON_ERROR)

    def on_clear(self, event):
        if wx.MessageBox("确认清空全部 Cookie？", "确认", wx.YES_NO | wx.ICON_WARNING) == wx.YES:
            self.store.clear_cookies()
            self.reload()


class TaskDetailDialog(wx.Dialog):
    def __init__(self, parent, task_id: int):
        super().__init__(parent, title=f"任务详情 #{task_id}", size=(780, 520))
        self.store = parent.store if parent else CrawlStore()
        sizer = wx.BoxSizer(wx.VERTICAL)
        notebook = wx.Notebook(self)
        rows = self.store.get_results(task_id)
        data_rows = [r for r in rows if r.get("kind") == "data"]
        link_rows = [r for r in rows if r.get("kind") == "link"]

        data_panel = wx.Panel(notebook)
        lst = wx.ListCtrl(data_panel, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        keys = []
        for r in data_rows:
            d = r["data"]
            if isinstance(d, dict):
                for k in d.keys():
                    if k not in keys:
                        keys.append(k)
        cols = (["url"] + keys) if data_rows else ["内容"]
        for i, c in enumerate(cols):
            lst.InsertColumn(i, str(c), width=160)
        for r in data_rows:
            d = r["data"]
            idx = lst.InsertItem(lst.GetItemCount(), str(r.get("url") or ""))
            if isinstance(d, dict):
                for j, c in enumerate(cols):
                    v = d.get(c) if c != "url" else r.get("url")
                    if v is None and c == "url":
                        v = r.get("url")
                    if c in d or c == "url":
                        lst.SetItem(idx, j, str(v if v is not None else ""))
        data_panel.SetSizer(wx.BoxSizer(wx.VERTICAL))
        data_panel.GetSizer().Add(lst, 1, wx.EXPAND)
        notebook.AddPage(data_panel, f"数据 ({len(data_rows)})")

        link_panel = wx.Panel(notebook)
        llst = wx.ListCtrl(link_panel, style=wx.LC_REPORT | wx.LC_SINGLE_SEL)
        llst.InsertColumn(0, "链接", width=680)
        for r in link_rows:
            llst.InsertItem(llst.GetItemCount(), r.get("url") or "")
        link_panel.SetSizer(wx.BoxSizer(wx.VERTICAL))
        link_panel.GetSizer().Add(llst, 1, wx.EXPAND)
        notebook.AddPage(link_panel, f"链接 ({len(link_rows)})")

        sizer.Add(notebook, 1, wx.EXPAND | wx.ALL, 8)
        btn = wx.Button(self, wx.ID_OK, label="关闭")
        sizer.Add(btn, 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        self.SetSizer(sizer)
        self.CenterOnParent()


class PlanDialog(wx.Dialog):
    def __init__(self, parent, script, schedule, store):
        super().__init__(parent, title="计划设置", size=(460, 380))
        self.store = store
        self.script = script
        panel = wx.Panel(self)
        sizer = wx.BoxSizer(wx.VERTICAL)
        self.enable = wx.CheckBox(panel, label="启用计划")
        self.enable.SetValue(bool((schedule or {}).get("enabled", False)))
        sizer.Add(self.enable, 0, wx.ALL, 8)

        kind_row = wx.BoxSizer(wx.HORIZONTAL)
        kind_row.Add(wx.StaticText(panel, label="周期"), 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        self.kind = wx.ComboBox(panel, choices=["interval", "daily", "weekly", "cron"], style=wx.CB_READONLY)
        self.kind.SetValue((schedule or {}).get("kind", "interval"))
        kind_row.Add(self.kind, 1, wx.ALL, 5)
        sizer.Add(kind_row, 0, wx.EXPAND)

        self.interval_row = self._add_row(panel, sizer, "间隔（秒）", str((schedule or {}).get("interval_secs", 3600)))
        self.time_row = self._add_row(panel, sizer, "时刻 HH:MM", str((schedule or {}).get("time_of_day", "03:00")))
        self.week_row = self._add_row(panel, sizer, "星期(1-7)", str((schedule or {}).get("weekdays", "1,2,3,4,5,6,7")))
        self.cron_row = self._add_row(panel, sizer, "cron 表达式", str((schedule or {}).get("cron", "*/30 9-17 * * 1-5")))
        self.params_row = self._add_row(panel, sizer, "参数 JSON",
                                        json.dumps((schedule or {}).get("params") or {}, ensure_ascii=False),
                                        multiline=True)
        self.auto_check = wx.CheckBox(panel, label="抓取完成后自动投递下载")
        sizer.Add(self.auto_check, 0, wx.ALL, 8)
        auto_cfg = {}
        for src in (schedule or {}).get("config", {}) or {}, (parent.current_script_cfg() if hasattr(parent, "current_script_cfg") else {}) or {}:
            auto_cfg.update(src)
        self.auto_check.SetValue(bool(auto_cfg.get("auto_download")))
        self.auto_threads = wx.SpinCtrl(panel, min=1, max=32, initial=int(auto_cfg.get("download_threads") or 4))
        self.auto_folder = wx.TextCtrl(panel, value=str(auto_cfg.get("download_folder") or ""))
        rows = wx.BoxSizer(wx.HORIZONTAL)
        rows.Add(wx.StaticText(panel, label="下载线程"), 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        rows.Add(self.auto_threads, 0, wx.ALL, 5)
        sizer.Add(rows, 0)
        rows2 = wx.BoxSizer(wx.HORIZONTAL)
        rows2.Add(wx.StaticText(panel, label="下载目录名"), 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        rows2.Add(self.auto_folder, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        sizer.Add(rows2, 0, wx.EXPAND)

        btns = wx.BoxSizer(wx.HORIZONTAL)
        del_btn = wx.Button(panel, label="删除计划")
        btns.Add(del_btn, 0, wx.ALL, 5)
        btns.AddStretchSpacer(1)
        btns.Add(wx.Button(panel, wx.ID_OK, label="保存"), 0, wx.ALL, 5)
        btns.Add(wx.Button(panel, wx.ID_CANCEL, label="取消"), 0, wx.ALL, 5)
        sizer.Add(btns, 0, wx.EXPAND | wx.ALL, 4)
        panel.SetSizer(sizer)
        outer = wx.BoxSizer(wx.VERTICAL)
        outer.Add(panel, 1, wx.EXPAND)
        self.SetSizer(outer)
        self.Fit()
        self.CenterOnParent()
        self._update_visibility()
        self.kind.Bind(wx.EVT_COMBOBOX, lambda e: self._update_visibility())
        del_btn.Bind(wx.EVT_BUTTON, self._on_delete)
        self.Bind(wx.EVT_BUTTON, self._on_ok, id=wx.ID_OK)

    def _add_row(self, panel, sizer, label, value, multiline=False):
        row = wx.BoxSizer(wx.HORIZONTAL)
        row.Add(wx.StaticText(panel, label=label, size=(100, -1)), 0, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        ctrl = wx.TextCtrl(panel, value=value, style=wx.TE_MULTILINE if multiline else 0)
        if multiline:
            ctrl.SetMinSize((300, 72))
        row.Add(ctrl, 1, wx.ALL | wx.ALIGN_CENTER_VERTICAL, 5)
        sizer.Add(row, 0, wx.EXPAND)
        return ctrl

    def _update_visibility(self):
        k = self.kind.GetValue()
        for ctrl, show in ((self.interval_row, k == "interval"), (self.time_row, k in ("daily", "weekly")),
                           (self.week_row, k == "weekly"), (self.cron_row, k == "cron")):
            ctrl.Enable(show)
        self.Layout()

    def _on_delete(self):
        self.store.delete_schedule(self.script)
        self.EndModal(wx.ID_CANCEL)

    def _on_ok(self, event):
        self.apply()

    def apply(self):
        if not self.enable.GetValue():
            sched = self.store.get_schedule(self.script)
            if sched:
                self.store.set_schedule_state(self.script, False)
            self.EndModal(wx.ID_OK)
            return
        kind = self.kind.GetValue()
        params = {}
        try:
            params = json.loads(self.params_row.GetValue() or "{}")
        except Exception:
            wx.MessageBox("参数 JSON 无效", "提示", wx.OK | wx.ICON_WARNING)
            return
        try:
            interval = max(1, int(self.interval_row.GetValue() or 0))
        except ValueError:
            wx.MessageBox("间隔必须为整数", "提示", wx.OK | wx.ICON_WARNING)
            return
        sched = {"kind": kind, "interval_secs": interval, "time_of_day": self.time_row.GetValue() or "03:00",
                 "weekdays": self.week_row.GetValue() or "1,2,3,4,5,6,7", "cron": self.cron_row.GetValue() or "",
                 "params": params, "enabled": True}
        nxt = cs.compute_next_run(sched)
        if not nxt:
            wx.MessageBox("无效的计划配置", "提示", wx.OK | wx.ICON_WARNING)
            return
        self.store.save_schedule(self.script, kind, interval, sched["time_of_day"], sched["weekdays"],
                                 sched["cron"], params, True, nxt)
        self._save_output_cfg()
        self.EndModal(wx.ID_OK)

    def _save_output_cfg(self):
        cfg_path = os.path.join(cf.get_crawl_dir(), "output_config.json")
        try:
            data = {}
            if os.path.exists(cfg_path):
                with open(cfg_path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            data[self.script] = {
                "auto_download": bool(self.auto_check.GetValue()),
                "download_threads": int(self.auto_threads.GetValue()),
                "download_folder": self.auto_folder.GetValue().strip(),
            }
            with open(cfg_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass


def create_crawl_panel(parent, frame=None):
    return CrawlPanel(parent, frame=frame)
