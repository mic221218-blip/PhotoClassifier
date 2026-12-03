"""Prepare the optional overview models without blocking the desktop."""
from __future__ import annotations

from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
import tkinter as tk
from tkinter import filedialog, ttk

from src.desktop_subjects import check_runtime
from src.paths import model_directories
from src.subject_models import ASSETS, ROOT, find_models, prepare_models


def _check_or_prepare(events, stop, check_only, source):
    """The worker only holds ordinary Python objects, including during desktop shutdown."""
    try:
        try:
            path = find_models()
        except FileNotFoundError:
            path = None
        if path is None and not check_only and not stop.is_set():
            path = prepare_models(
                model_directories(ROOT)[0], source=source, cancelled=stop.is_set,
                progress=lambda done, total, name: events.put(("progress", done, total, name)),
            )
        runtime_issue = ""
        if not stop.is_set():
            try:
                check_runtime()
            except RuntimeError as exc:
                runtime_issue = str(exc)
        events.put(("checked", path, runtime_issue))
    except Exception as exc:
        events.put(("error", str(exc)))


def open_model_setup(app, on_ready=None):
    dialog = app.root.children.get("subject_models")
    if dialog is None:
        return ModelSetupDialog(app.root, on_ready)
    dialog.deiconify()
    dialog.lift()
    dialog.focus_set()
    if on_ready is not None and not dialog.stop.is_set():
        dialog.on_ready = on_ready
        dialog.continue_if_ready()
    return dialog


class ModelSetupDialog(tk.Toplevel):
    def __init__(self, root, on_ready):
        super().__init__(root, name="subject_models")
        self.title("准备题材模型")
        self.transient(root)
        panel = ttk.Frame(self, padding=16)
        panel.pack(fill="both", expand=True)
        total_mb = sum(asset.size for asset in ASSETS) / 1024**2
        ttk.Label(panel, text=f"题材模型共 {total_mb:.0f} MB，准备好后可以离线使用。").pack(anchor="w")
        self.status = ttk.Label(panel, wraplength=480)
        self.status.pack(anchor="w", pady=(8, 0))
        self.runtime = ttk.Label(panel, wraplength=480)
        self.runtime.pack(anchor="w", pady=(0, 8))
        self.bar = ttk.Progressbar(panel, maximum=100)
        self.bar.pack(fill="x")
        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=(10, 0))
        self.download = ttk.Button(buttons, text="下载模型", command=self.start_preparation)
        self.local = ttk.Button(buttons, text="从本机导入", command=self.choose_source)
        self.retry = ttk.Button(buttons, text="重新检查", command=self.check)
        self.cancel = ttk.Button(buttons, command=self.close)
        self.cancel.pack(side="right")

        self.events = SimpleQueue()
        self.stop = Event()
        self.on_ready = on_ready
        self.ready = False
        self.poll_job = None
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.check()

    def check(self):
        self.start(check_only=True)

    def start_preparation(self, source=None):
        self.start(check_only=False, source=source)

    def start(self, *, check_only, source=None):
        if self.poll_job is not None:
            return
        self.ready = False
        self.runtime.configure(text="")
        for button in (self.download, self.local, self.retry):
            button.pack_forget()
        self.status.configure(text="正在检查本机模型和运行库…" if check_only else "正在准备题材模型…")
        self.bar.configure(value=0)
        self.cancel.configure(text="停止")
        Thread(target=_check_or_prepare, args=(self.events, self.stop, check_only, source),
               name="subject-model-setup", daemon=True).start()
        self.poll_job = self.after(60, self.poll)

    def poll(self):
        self.poll_job = None
        while True:
            try:
                kind, *payload = self.events.get_nowait()
            except Empty:
                self.poll_job = self.after(60, self.poll)
                return
            if kind == "progress":
                if not self.stop.is_set():
                    done, total, name = payload
                    self.bar.configure(value=100 * done / total)
                    self.status.configure(text=f"{name} · {done / 1024**2:.0f} / {total / 1024**2:.0f} MB")
                continue
            if self.stop.is_set():
                self.destroy()
                return
            self.cancel.configure(text="关闭")
            if kind == "error":
                self.status.configure(text=payload[0])
                self.retry.pack(side="left")
                return
            path, runtime_issue = payload
            self.runtime.configure(text=runtime_issue or "题材分析运行库已就绪")
            if path is None:
                self.status.configure(text="题材模型缺失或校验未通过。可从 Hugging Face 下载或从本机导入。")
                self.download.pack(side="left")
                self.local.pack(side="left", padx=8)
            else:
                self.bar.configure(value=100)
                self.status.configure(text=f"模型文件已就绪 · {path}")
                self.ready = not runtime_issue
                if runtime_issue:
                    self.retry.pack(side="left")
                self.continue_if_ready()
            return

    def continue_if_ready(self):
        if self.ready and self.on_ready is not None:
            callback = self.on_ready
            self.destroy()
            callback()

    def choose_source(self):
        path = filedialog.askdirectory(parent=self, title="选择含 clip 和 segformer-b0 的目录", mustexist=True)
        if path:
            self.start_preparation(Path(path))

    def close(self):
        if self.poll_job is None:
            self.destroy()
        else:
            self.stop.set()
            self.on_ready = None
            self.cancel.configure(state="disabled")
            self.status.configure(text="正在停止…")

    def destroy(self):
        self.stop.set()
        self.on_ready = None
        if self.poll_job is not None:
            self.after_cancel(self.poll_job)
        super().destroy()
