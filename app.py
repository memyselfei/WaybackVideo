# -*- coding: utf-8 -*-
"""Wayback 推特视频存档检测器 — Windows 桌面小工具。"""
from __future__ import annotations

import json
import os
import queue
import sys
import threading
import webbrowser
from collections import Counter
from pathlib import Path
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from core import (
    CheckResult,
    STATUS_ID_RE,
    SnapshotInfo,
    VideoCandidate,
    analyze_link,
    analyze_snapshot,
    download_video,
    format_size,
    guess_filename,
    guess_photo_filename,
    pick_snapshots,
    resolve_snapshots,
    make_sessions,
    site_folder_name,
    snapshot_page_url,
)

APP_TITLE = "Wayback 推特视频/照片存档检测器"
BG = "#14161a"
PANEL = "#1d2026"
FG = "#e8eaed"
MUTED = "#9aa0a6"
ACCENT = "#4f8cff"
GREEN = "#42c47a"
AMBER = "#e6b450"
RED = "#ef6b6b"


def format_speed(bytes_per_sec: float) -> str:
    if bytes_per_sec <= 0:
        return ""
    return format_size(int(bytes_per_sec)) + "/s"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("1040x720")
        self.root.minsize(880, 600)
        self.root.configure(bg=BG)

        self.ui_queue: "queue.Queue[tuple]" = queue.Queue()
        self.results: list[CheckResult] = []
        self.row_map: dict[str, tuple[int, int]] = {}
        self.choice_states: dict[int, dict] = {}
        self.busy = False
        self.worker: threading.Thread | None = None
        self.cancel_flag = threading.Event()

        self.base_dir = self._base_dir()
        self.config_path = self._config_dir() / "config.json"
        self.legacy_config_path = self.base_dir / "wayback_config.json"
        self.output_dir = self._load_output_dir()
        self.output_dir.mkdir(parents=True, exist_ok=True)

        self._style()
        self._build_ui()
        self.root.after(100, self._poll_queue)

    @staticmethod
    def _base_dir() -> Path:
        # PyInstaller 打包后以 exe 所在目录为输出根目录
        if getattr(os, "frozen", False):
            return Path(os.path.dirname(os.path.abspath(sys.executable)))
        return Path(os.path.dirname(os.path.abspath(__file__)))

    @staticmethod
    def _config_dir() -> Path:
        # 配置放 APPDATA，避免 exe 在临时目录运行时设置也跟着丢
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "WaybackVideo"
        return Path.home() / ".config" / "WaybackVideo"

    def _default_output_dir(self) -> Path:
        # 默认放「文档\WaybackVideo」，不跟随 exe 所在目录（避免 exe 在临时目录时文件被清掉）
        docs = Path.home() / "Documents"
        if not docs.exists():
            docs = Path.home()
        return docs / "WaybackVideo"

    def _load_output_dir(self) -> Path:
        for cfg in (self.config_path, self.legacy_config_path):
            try:
                data = json.loads(cfg.read_text(encoding="utf-8"))
                saved = str(data.get("output_dir") or "").strip()
                if not saved:
                    continue
                p = Path(saved).expanduser()
                if not p.is_absolute():
                    continue
                temp_env = os.environ.get("TEMP") or os.environ.get("TMP")
                if temp_env:
                    try:
                        p.resolve().relative_to(Path(temp_env).resolve())
                        continue  # 旧配置指向临时目录，不采用
                    except ValueError:
                        pass
                return p
            except Exception:
                continue
        return self._default_output_dir()

    def _save_output_dir(self):
        try:
            self.config_path.parent.mkdir(parents=True, exist_ok=True)
            self.config_path.write_text(
                json.dumps({"output_dir": str(self.output_dir)}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError:
            pass

    def choose_output_dir(self):
        if self.busy:
            return
        initial = str(self.output_dir if self.output_dir.exists() else Path.home())
        chosen = filedialog.askdirectory(
            title="选择保存文件夹（里面会自动按网站分 videos / photos）",
            initialdir=initial,
            mustexist=True,
        )
        if not chosen:
            return
        new_dir = Path(chosen).expanduser()
        try:
            new_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"无法使用这个文件夹：\n{new_dir}\n\n{exc}")
            return
        self.output_dir = new_dir
        self.output_var.set(str(self.output_dir))
        self._save_output_dir()
        self._log(f"保存文件夹已切换为：{self.output_dir}")

    def _style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=BG, foreground=FG, fieldbackground=PANEL)
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=PANEL)
        style.configure("TLabel", background=BG, foreground=FG,
                        font=("Microsoft YaHei UI", 10))
        style.configure("Title.TLabel", font=("Microsoft YaHei UI", 17, "bold"))
        style.configure("Sub.TLabel", foreground=MUTED,
                        font=("Microsoft YaHei UI", 9))
        style.configure("TButton", font=("Microsoft YaHei UI", 10),
                        padding=(14, 7), background="#2a2f38", foreground=FG,
                        borderwidth=0, focusthickness=0)
        style.map("TButton",
                  background=[("active", "#363d49"), ("disabled", "#20242b")],
                  foreground=[("disabled", "#6b7280")])
        style.configure("Accent.TButton", background=ACCENT, foreground="#ffffff")
        style.map("Accent.TButton",
                  background=[("active", "#6aa1ff"), ("disabled", "#2b3b57")])
        style.configure("TCombobox", fieldbackground=PANEL, background=PANEL,
                        foreground=FG, arrowcolor=FG, padding=4)
        style.configure("Treeview", background=PANEL, fieldbackground=PANEL,
                        foreground=FG, rowheight=28, borderwidth=0,
                        font=("Microsoft YaHei UI", 9))
        style.configure("Treeview.Heading", background="#242830",
                        foreground=MUTED, relief="flat",
                        font=("Microsoft YaHei UI", 9, "bold"))
        style.map("Treeview", background=[("selected", "#2f4468")],
                  foreground=[("selected", "#ffffff")])

    def _build_ui(self):
        root = self.root
        wrap = ttk.Frame(root, padding=(18, 14, 18, 12))
        wrap.pack(fill="both", expand=True)

        ttk.Label(wrap, text="🐦 Wayback 推特视频/照片存档检测器", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            wrap,
            text="粘贴 Wayback 链接、日历页链接或原推链接（一行一条）→ 按「存档时间」策略自动选快照 → 检测并下载视频/照片",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(2, 8))

        # 输入区
        input_frame = tk.Frame(wrap, bg=PANEL, highlightthickness=1,
                               highlightbackground="#2c313a")
        input_frame.pack(fill="x")
        self.input_text = tk.Text(
            input_frame, height=5, bg=PANEL, fg=FG, insertbackground=FG,
            relief="flat", wrap="word", font=("Consolas", 10),
            padx=10, pady=8, selectbackground="#2f4468",
        )
        self.input_text.pack(fill="x")
        self.input_text.insert(
            "1.0",
            "https://twitter.com/用户名/status/1234567890",
        )
        self.input_text.bind("<FocusIn>", self._clear_placeholder)

        # 选项行
        opt = ttk.Frame(wrap)
        opt.pack(fill="x", pady=(10, 8))
        ttk.Label(opt, text="存档时间：").pack(side="left")
        self.snapshot_mode_var = tk.StringVar(value="保留最新")
        self.snapshot_combo = ttk.Combobox(
            opt, textvariable=self.snapshot_mode_var,
            values=["保留最新", "保留最旧", "全部保留"],
            state="readonly", width=9,
        )
        self.snapshot_combo.pack(side="left", padx=(0, 14))
        ttk.Label(opt, text="网络：").pack(side="left")
        self.proxy_var = tk.StringVar(value="自动")
        self.proxy_combo = ttk.Combobox(
            opt, textvariable=self.proxy_var, values=["自动", "直连", "手动"],
            state="readonly", width=7,
        )
        self.proxy_combo.pack(side="left")
        self.proxy_combo.bind("<<ComboboxSelected>>", self._on_proxy_change)
        self.proxy_entry = tk.Entry(
            opt, width=22, bg=PANEL, fg=FG, insertbackground=FG,
            relief="flat", font=("Consolas", 9),
        )
        self.proxy_entry.insert(0, "http://127.0.0.1:7890")
        self.proxy_entry.configure(state="disabled")
        self.proxy_entry.pack(side="left", padx=(6, 0))
        ttk.Label(opt, text="（自动 = 系统代理/Clash 常见端口）",
                  style="Sub.TLabel").pack(side="left", padx=(8, 0))

        # 保存文件夹
        save_row = ttk.Frame(wrap)
        save_row.pack(fill="x", pady=(0, 8))
        ttk.Label(save_row, text="保存到：").pack(side="left")
        self.output_var = tk.StringVar(value=str(self.output_dir))
        self.output_entry = tk.Entry(
            save_row, textvariable=self.output_var, state="readonly",
            readonlybackground=PANEL, fg=FG, relief="flat",
            font=("Microsoft YaHei UI", 9),
        )
        self.output_entry.pack(side="left", fill="x", expand=True, padx=(0, 8), ipady=4)
        self.btn_choose = ttk.Button(save_row, text="选择文件夹…",
                                     command=self.choose_output_dir)
        self.btn_choose.pack(side="left")
        ttk.Button(save_row, text="打开文件夹",
                   command=self._open_output).pack(side="left", padx=(8, 0))

        # 按钮行
        btns = ttk.Frame(wrap)
        btns.pack(fill="x", pady=(0, 10))
        self.btn_check = ttk.Button(btns, text="① 检测链接", style="Accent.TButton",
                                    command=self.start_check)
        self.btn_check.pack(side="left")
        self.btn_download = ttk.Button(btns, text="② 下载可下载的视频和照片",
                                       command=self.start_download, state="disabled")
        self.btn_download.pack(side="left", padx=(8, 0))
        ttk.Button(btns, text="清空", command=self.clear_all).pack(side="left", padx=(8, 0))

        # 状态 + 进度条（百分比 + 速度）
        self.status_var = tk.StringVar(value="就绪")
        ttk.Label(wrap, textvariable=self.status_var, style="Sub.TLabel").pack(
            anchor="w", pady=(0, 4)
        )
        prog = ttk.Frame(wrap)
        prog.pack(fill="x", pady=(0, 10))
        self.progress_var = tk.DoubleVar(value=0.0)
        self.progress_bar = ttk.Progressbar(
            prog, variable=self.progress_var, maximum=100.0, mode="determinate"
        )
        self.progress_bar.pack(side="left", fill="x", expand=True)
        self.percent_var = tk.StringVar(value="0%")
        ttk.Label(prog, textvariable=self.percent_var, width=6,
                  font=("Microsoft YaHei UI", 10, "bold")).pack(side="left", padx=(8, 0))
        self.speed_var = tk.StringVar(value="")
        ttk.Label(prog, textvariable=self.speed_var, style="Sub.TLabel",
                  width=16).pack(side="left", padx=(4, 0))

        # 结果表格
        tree_holder = tk.Frame(wrap, bg=BG)
        tree_holder.pack(fill="both", expand=True)
        cols = ("time", "status", "message", "link")
        self.tree = ttk.Treeview(tree_holder, columns=cols, show="headings", height=10)
        self.tree.heading("time", text="存档时间")
        self.tree.heading("status", text="状态")
        self.tree.heading("message", text="说明")
        self.tree.heading("link", text="视频链接 / 页面")
        self.tree.column("time", width=145, minwidth=120, stretch=False)
        self.tree.column("status", width=110, minwidth=90, stretch=False)
        self.tree.column("message", width=390, minwidth=220, stretch=True)
        self.tree.column("link", width=330, minwidth=180, stretch=True)
        vsb = ttk.Scrollbar(tree_holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        self.tree.tag_configure("ok", foreground=GREEN)
        self.tree.tag_configure("warn", foreground=AMBER)
        self.tree.tag_configure("bad", foreground="#c98a8a")
        self.tree.tag_configure("info", foreground="#8db4ff")
        self.tree.bind("<Double-1>", self._on_double_click)

        # 日志区
        log_frame = tk.Frame(wrap, bg=PANEL, highlightthickness=1,
                             highlightbackground="#2c313a")
        log_frame.pack(fill="x", pady=(10, 0))
        self.log_text = tk.Text(
            log_frame, height=6, bg=PANEL, fg=MUTED, relief="flat",
            wrap="word", font=("Consolas", 9), padx=10, pady=6,
        )
        self.log_text.pack(fill="x")
        self.log_text.configure(state="disabled")

    def _clear_placeholder(self, _event=None):
        content = self.input_text.get("1.0", "end").strip()
        if content == "https://twitter.com/用户名/status/1234567890":
            self.input_text.delete("1.0", "end")

    def _on_proxy_change(self, _event=None):
        state = "normal" if self.proxy_var.get() == "手动" else "disabled"
        self.proxy_entry.configure(state=state)

    def _proxy_args(self):
        mode = self.proxy_var.get()
        if mode == "直连":
            return "direct", ""
        if mode == "手动":
            return "manual", self.proxy_entry.get().strip()
        return "auto", ""

    def _log(self, text: str):
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text.rstrip() + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _enqueue(self, kind: str, *payload):
        self.ui_queue.put((kind, payload))

    def _handle_choice(self, req_id: int, idx: int, total: int,
                       link: str, snapshots: list[SnapshotInfo]):
        state = self.choice_states.get(req_id)
        if state is None:
            return
        selected = None
        try:
            selected = self._ask_snapshots(idx, total, link, snapshots)
        except Exception as exc:
            self._log(f"  ⚠️ 选择存档时间出错：{exc}")
        finally:
            state["value"] = selected
            state["event"].set()

    def _ask_snapshots(self, idx: int, total: int, link: str,
                       snapshots: list[SnapshotInfo]):
        dlg = tk.Toplevel(self.root)
        dlg.title(f"选择存档时间（第 {idx}/{total} 条）")
        dlg.configure(bg=BG)
        dlg.transient(self.root)
        dlg.minsize(640, 380)

        wrap = ttk.Frame(dlg, padding=(14, 12))
        wrap.pack(fill="both", expand=True)
        ttk.Label(
            wrap,
            text=f"共找到 {len(snapshots)} 个存档时间",
            font=("Microsoft YaHei UI", 12, "bold"),
        ).pack(anchor="w")
        ttk.Label(wrap, text=link, style="Sub.TLabel",
                  wraplength=660, justify="left").pack(anchor="w", pady=(2, 4))
        ttk.Label(
            wrap,
            text="默认选中最新 1 个；按住 Ctrl / Shift 可多选，点「全选」可全部检测并保存。",
            style="Sub.TLabel",
        ).pack(anchor="w", pady=(0, 8))

        tree_holder = tk.Frame(wrap, bg=BG)
        tree_holder.pack(fill="both", expand=True)
        tree = ttk.Treeview(
            tree_holder, columns=("time", "status", "type"),
            show="headings", selectmode="extended", height=11,
        )
        tree.heading("time", text="存档时间")
        tree.heading("status", text="HTTP 状态")
        tree.heading("type", text="类型 / 备注")
        tree.column("time", width=190, minwidth=160, stretch=False)
        tree.column("status", width=95, minwidth=75, stretch=False)
        tree.column("type", width=300, minwidth=160, stretch=True)
        vsb = ttk.Scrollbar(tree_holder, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=vsb.set)
        tree.pack(side="left", fill="both", expand=True)
        vsb.pack(side="right", fill="y")
        tree.tag_configure("non200", foreground=AMBER)

        for i, snap in enumerate(snapshots):
            status = snap.statuscode or "-"
            note = snap.mimetype or ""
            if snap.length:
                size = format_size(snap.length)
                if size:
                    note = f"{note} · 约 {size}" if note else f"约 {size}"
            tags = ("non200",) if snap.statuscode and snap.statuscode != "200" else ()
            tree.insert("", "end", iid=str(i),
                        values=(snap.display_time, status, note), tags=tags)

        default_index = len(snapshots) - 1
        for i, snap in enumerate(snapshots):
            if snap.statuscode in ("", "200"):
                default_index = i
        if snapshots:
            latest = str(default_index)
            tree.selection_set(latest)
            tree.focus(latest)
            tree.see(latest)

        bottom = ttk.Frame(wrap)
        bottom.pack(fill="x", pady=(10, 0))
        count_var = tk.StringVar()

        def update_count(*_args):
            count_var.set(f"已选 {len(tree.selection())} / {len(snapshots)} 个")

        tree.bind("<<TreeviewSelect>>", update_count)
        update_count()

        def select_all():
            tree.selection_set(tuple(str(i) for i in range(len(snapshots))))
            update_count()

        def clear_selection():
            tree.selection_set(())
            update_count()

        result = {"value": None}

        def confirm():
            indexes = sorted(int(i) for i in tree.selection())
            if not indexes:
                messagebox.showinfo(APP_TITLE, "请至少选择一个存档时间。", parent=dlg)
                return
            result["value"] = [snapshots[i] for i in indexes]
            dlg.destroy()

        def cancel():
            result["value"] = None
            dlg.destroy()

        ttk.Label(bottom, textvariable=count_var, style="Sub.TLabel").pack(side="left")
        ttk.Button(bottom, text="确定并检测", style="Accent.TButton",
                   command=confirm).pack(side="right")
        ttk.Button(bottom, text="取消", command=cancel).pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="清空选择", command=clear_selection).pack(side="right", padx=(8, 0))
        ttk.Button(bottom, text="全选", command=select_all).pack(side="right", padx=(8, 0))

        dlg.protocol("WM_DELETE_WINDOW", cancel)
        dlg.bind("<Return>", lambda _e: confirm())
        dlg.bind("<Escape>", lambda _e: cancel())
        dlg.update_idletasks()
        w, h = 720, 470
        x = self.root.winfo_rootx() + max(0, (self.root.winfo_width() - w) // 2)
        y = self.root.winfo_rooty() + max(0, (self.root.winfo_height() - h) // 2)
        dlg.geometry(f"{w}x{h}+{x}+{y}")
        dlg.grab_set()
        dlg.focus_set()
        self.root.wait_window(dlg)
        return result["value"]

    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.ui_queue.get_nowait()
                if kind == "log":
                    self._log(payload[0])
                elif kind == "status":
                    self.status_var.set(payload[0])
                elif kind == "progress":
                    pct = max(0.0, min(100.0, float(payload[0])))
                    self.progress_var.set(pct)
                    self.percent_var.set(f"{pct:.0f}%")
                    self.speed_var.set(payload[1] if len(payload) > 1 and payload[1] else "")
                elif kind == "checked":
                    self._on_checked(payload[0])
                elif kind == "choose":
                    self._handle_choice(payload[0], payload[1], payload[2],
                                        payload[3], payload[4])
                elif kind == "done":
                    self._on_worker_done(payload[0])
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _get_links(self):
        raw = self.input_text.get("1.0", "end")
        links = []
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if "web.archive.org/web/" not in line:
                # 允许只贴了一部分，但提示
                pass
            links.append(line)
        # 去重保序
        seen = set()
        out = []
        for l in links:
            if l not in seen:
                seen.add(l)
                out.append(l)
        return out

    def _set_busy(self, busy: bool):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.btn_check.configure(state=state)
        self.btn_choose.configure(state=state)
        self.snapshot_combo.configure(state="disabled" if busy else "readonly")
        if not busy:
            has_dl = any(r.has_downloadable or r.has_downloadable_photo for r in self.results)
            self.btn_download.configure(state="normal" if has_dl else "disabled")
        else:
            self.btn_download.configure(state="disabled")

    def clear_all(self):
        if self.busy:
            return
        self.input_text.delete("1.0", "end")
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.results.clear()
        self.row_map.clear()
        self.choice_states.clear()
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")
        self.btn_download.configure(state="disabled")
        self.status_var.set("就绪")
        self.progress_var.set(0.0)
        self.percent_var.set("0%")
        self.speed_var.set("")

    def start_check(self):
        if self.busy:
            return
        links = self._get_links()
        if not links:
            messagebox.showinfo(APP_TITLE, "请先粘贴至少一条 Twitter/X 原推链接或 Wayback 链接。")
            return
        self.results.clear()
        self.row_map.clear()
        self.choice_states.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._set_busy(True)
        snapshot_mode = self.snapshot_mode_var.get()
        self.status_var.set(f"正在解析 {len(links)} 条链接的存档时间…")
        self.progress_var.set(0.0)
        self.percent_var.set("0%")
        self.speed_var.set("")
        self._log(f"开始解析 {len(links)} 条链接的全部存档时间（策略：{snapshot_mode}）")

        def worker():
            mode, manual = self._proxy_args()
            primary, fallback = make_sessions(mode, manual)
            chosen_jobs = []
            seen = set()
            for idx, link in enumerate(links, 1):
                self._enqueue("log", f"[{idx}/{len(links)}] 解析存档时间：{link[:110]}")
                self._enqueue("status", f"解析存档时间 {idx}/{len(links)}…")
                try:
                    target, snaps, err = resolve_snapshots(link, primary, fallback)
                except Exception as exc:
                    target, snaps, err = None, [], f"解析存档时间异常：{exc}"
                if not snaps:
                    result = CheckResult(input_url=link, page_status="error",
                                         message=err or "没有找到这条链接的存档时间")
                    self._enqueue("checked", result)
                    continue

                picked = pick_snapshots(snaps, snapshot_mode)
                self._enqueue(
                    "log",
                    f"  找到 {len(snaps)} 个存档时间，策略「{snapshot_mode}」→ 保留 {len(picked)} 个",
                )
                for snap in picked:
                    original = snap.original or target or ""
                    key = (snap.timestamp, original.lower())
                    if key in seen:
                        continue
                    seen.add(key)
                    chosen_jobs.append((snap, target or original))

            total_jobs = len(chosen_jobs)
            if total_jobs == 0:
                self._enqueue("log", "没有可检测的存档快照。")
                self._enqueue("done", "check")
                return

            self._enqueue("log", f"开始检测按策略保留的 {total_jobs} 个存档快照")
            for j, (snap, target) in enumerate(chosen_jobs, 1):
                self._enqueue("status", f"检测快照 {j}/{total_jobs}：{snap.display_time}…")
                try:
                    result = analyze_snapshot(snap, target, primary, fallback)
                except Exception as exc:
                    original = snap.original or target
                    result = CheckResult(
                        input_url=snapshot_page_url(snap.timestamp, original),
                        timestamp=snap.timestamp,
                        original_url=original,
                        page_status="error",
                        message=f"检测异常：{exc}",
                    )
                self._enqueue("checked", result)
                self._enqueue("progress", j / total_jobs * 100,
                              f"已检测 {j}/{total_jobs}")
            self._enqueue("done", "check")

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    def _insert_row(self, status_text: str, message: str, link: str, tag: str,
                    row_ref: tuple[int, int] | None = None, timestamp: str = ""):
        item = self.tree.insert(
            "", "end", values=(timestamp, status_text, message, link), tags=(tag,)
        )
        if row_ref is not None:
            self.row_map[item] = row_ref
        return item

    def _on_checked(self, result: CheckResult):
        idx = len(self.results)
        self.results.append(result)
        ts_text = result.timestamp or ""
        if len(ts_text) >= 14:
            ts_text = f"{ts_text[0:4]}-{ts_text[4:6]}-{ts_text[6:8]} {ts_text[8:10]}:{ts_text[10:12]}:{ts_text[12:14]}"
        if result.page_status != "ok":
            self._insert_row("❌ 失败", result.message, result.input_url, "bad",
                             timestamp=ts_text)
            self._log(f"  ❌ {result.message}")
            return
        if not result.candidates and not result.photos:
            self._insert_row("⚠️ 无媒体", result.message, result.input_url, "warn",
                             timestamp=ts_text)
            self._log(f"  [{ts_text or '-'}] ⚠️ {result.message}")
            return
        for ci, cand in enumerate(result.candidates):
            if cand.status == "available":
                if cand.kind == "m3u8":
                    msg = "已存档，可下载（HLS 流，自动合成 mp4）"
                else:
                    size = format_size(cand.size)
                    msg = "已存档，可下载" + (f"（约 {size}）" if size else "")
                tag = "ok"
                label = "✅ 可下载"
            elif cand.status == "not_archived":
                msg = "视频文件未被存档（空壳）" + (f"：{cand.detail}" if cand.detail else "")
                tag = "warn"
                label = "⚠️ 未存档"
            else:
                msg = "检查失败：" + (cand.detail or "")
                tag = "bad"
                label = "❌ 出错"
            self._insert_row(label, f"{msg} [{cand.kind}]", cand.url, tag, (idx, ci),
                             timestamp=ts_text)
        for pi, photo in enumerate(result.photos, 1):
            if photo.status == "available":
                size = format_size(photo.size)
                msg = "照片已存档，可下载" + (f"（约 {size}）" if size else "")
                tag = "ok"
                label = "✅ 照片"
            elif photo.status == "not_archived":
                msg = "照片未被存档" + (f"：{photo.detail}" if photo.detail else "")
                tag = "warn"
                label = "⚠️ 照片未存档"
            else:
                msg = "检查失败：" + (photo.detail or "")
                tag = "bad"
                label = "❌ 照片出错"
            self._insert_row(label, f"{msg} [photo {pi}]", photo.url, tag, (idx, 1000 + pi),
                             timestamp=ts_text)
        self._log(f"  [{ts_text or '-'}] {result.message}")
        if result.page_title:
            self._log(f"  页面标题：{result.page_title}")

    def _on_worker_done(self, kind: str):
        self._set_busy(False)
        self.progress_var.set(100.0)
        self.percent_var.set("100%")
        if kind == "check":
            total = len(self.results)
            if total == 0:
                self.status_var.set("检测完成：没有选择任何存档快照")
                self.speed_var.set("")
                self._log("检测完成（未选择任何快照）。")
                return
            good = sum(1 for r in self.results if r.has_downloadable or r.has_downloadable_photo)
            shell = sum(1 for r in self.results if r.page_status == "ok"
                        and (r.candidates or r.photos)
                        and not r.has_downloadable and not r.has_downloadable_photo)
            self.status_var.set(f"检测完成：{total} 个快照，{good} 个有可下载媒体，{shell} 个空壳")
            self.speed_var.set(f"共 {total} 个快照")
            self._log("检测完成。")
        else:
            self.status_var.set("下载完成")
            self.speed_var.set("完成")

    def _on_double_click(self, _event=None):
        sel = self.tree.selection()
        if not sel:
            return
        item = sel[0]
        values = self.tree.item(item, "values")
        link = values[3] if len(values) > 3 else ""
        if link:
            webbrowser.open(link)

    def start_download(self):
        if self.busy:
            return
        jobs = []
        n_videos = 0
        n_photos = 0

        def result_key(result: CheckResult):
            target = result.original_url or result.input_url or ""
            m = STATUS_ID_RE.search(target)
            return (site_folder_name(result), m.group(1) if m else target)

        key_counts = Counter()
        for result in self.results:
            if result.page_status == "ok":
                key_counts[result_key(result)] += 1

        def add_ts_suffix(filename: str, result: CheckResult) -> str:
            if key_counts.get(result_key(result), 0) <= 1 or not result.timestamp:
                return filename
            p = Path(filename)
            return f"{p.stem}_{result.timestamp}{p.suffix}"

        for ri, result in enumerate(self.results):
            site = site_folder_name(result)
            video_dir = self.output_dir / site / "videos"
            photo_dir = self.output_dir / site / "photos"
            ready = [c for c in result.candidates
                     if c.status == "available" and c.kind in ("mp4", "m3u8")]
            for k, cand in enumerate(ready, 1):
                filename = guess_filename(result, cand, k if len(ready) > 1 else 0)
                filename = add_ts_suffix(filename, result)
                jobs.append((cand, video_dir / filename))
                n_videos += 1
            ready_photos = [p for p in result.photos if p.status == "available"]
            for pi, photo in enumerate(ready_photos, 1):
                filename = guess_photo_filename(result, photo, pi)
                filename = add_ts_suffix(filename, result)
                jobs.append((photo, photo_dir / filename))
                n_photos += 1
        if not jobs:
            messagebox.showinfo(APP_TITLE, "没有可下载的视频或照片。")
            return
        if not messagebox.askyesno(
            APP_TITLE,
            f"将下载 {n_videos} 个视频、{n_photos} 张照片到：\n{self.output_dir}（按网站分文件夹）\n\n继续？"
        ):
            return
        self._set_busy(True)
        self.status_var.set("准备下载…")
        self.progress_var.set(0.0)
        self.percent_var.set("0%")
        self.speed_var.set("")
        self._log(f"开始下载 {n_videos} 个视频、{n_photos} 张照片到 {self.output_dir}")

        def worker():
            import time
            mode, manual = self._proxy_args()
            primary, fallback = make_sessions(mode, manual)
            ok = 0
            total_jobs = len(jobs)
            for i, (cand, dest) in enumerate(jobs, 1):
                try:
                    rel = dest.relative_to(self.output_dir)
                except ValueError:
                    rel = dest.name
                self._enqueue("log", f"下载 [{i}/{total_jobs}] → {rel}")
                self._enqueue("status", f"下载中 {i}/{total_jobs}…")
                self._enqueue("progress", (i - 1) / total_jobs * 100, "")
                job_start = time.time()
                state = {"last_ui": 0.0, "done_bytes": 0}

                def cb(done, total, extra=0, _i=i, _name=str(rel),
                       _kind=cand.kind, _state=state, _start=job_start):
                    now = time.time()
                    if _kind == "m3u8":
                        frac = (done / total) if total else 0.0
                        bytes_done = float(extra or 0)
                    else:
                        frac = (done / total) if total else 0.0
                        bytes_done = float(done or 0)
                    _state["done_bytes"] = bytes_done
                    elapsed = now - _start
                    speed = bytes_done / elapsed if elapsed > 0.15 and bytes_done > 0 else 0.0
                    overall = ((_i - 1) + max(0.0, min(1.0, frac))) / total_jobs * 100
                    if now - _state["last_ui"] >= 0.25:
                        _state["last_ui"] = now
                        sp = format_speed(speed)
                        self._enqueue("progress", overall, sp)
                        if frac > 0:
                            part = f" {frac * 100:.0f}%"
                        elif bytes_done > 0:
                            part = f" {format_size(int(bytes_done))}"
                        else:
                            part = ""
                        self._enqueue("status",
                                      f"下载中 {_i}/{total_jobs}：{_name}{part}" + (f" · {sp}" if sp else ""))

                try:
                    saved = download_video(cand, dest, primary, cb, fallback)
                    ok += 1
                    try:
                        saved_rel = saved.relative_to(self.output_dir)
                    except ValueError:
                        saved_rel = saved.name
                    self._enqueue("log", f"  ✅ 已保存：{saved_rel}")
                except Exception as exc:
                    self._enqueue("log", f"  ❌ {rel} 失败：{exc}")
                self._enqueue("progress", i / total_jobs * 100,
                              f"已完成 {i}/{total_jobs}")
            self._enqueue("log", f"下载结束：成功 {ok}/{total_jobs}")
            self._enqueue("done", "download")

        self.worker = threading.Thread(target=worker, daemon=True)
        self.worker.start()

    def _open_output(self):
        try:
            self.output_dir.mkdir(parents=True, exist_ok=True)
            os.startfile(str(self.output_dir))  # type: ignore[attr-defined]
        except Exception:
            webbrowser.open(self.output_dir.as_uri())


def main():
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()