"""Local, photographer-operated timer for the comparison with the usual Lightroom workflow."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime
import sqlite3
from time import time
import tkinter as tk
from tkinter import ttk


def open_trial(app):
    previous = getattr(app, "_subject_trial_window", None)
    if previous is not None and previous.winfo_exists():
        previous.lift()
        return previous
    window = tk.Toplevel(app.root)
    app._subject_trial_window = window
    window.transient(app.root)
    window.title("记录选片试用")
    box = ttk.Frame(window, padding=16)
    box.pack(fill="both", expand=True)
    box.columnconfigure(1, weight=1)
    with closing(sqlite3.connect(app.db_path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("""CREATE TABLE IF NOT EXISTS subject_trials (
            id INTEGER PRIMARY KEY, session TEXT NOT NULL, workflow TEXT NOT NULL,
            started REAL NOT NULL, finished REAL, browsed INTEGER, saved_steps TEXT, reuse TEXT, subject TEXT,
            feedback_pending INTEGER NOT NULL DEFAULT 0, outcome TEXT NOT NULL DEFAULT 'ready')""")
        columns = {row[1] for row in db.execute("PRAGMA table_info(subject_trials)")}
        for column, definition in (("subject", "TEXT"), ("feedback_pending", "INTEGER NOT NULL DEFAULT 0"),
                                   ("outcome", "TEXT NOT NULL DEFAULT 'ready'")):
            if column not in columns:
                db.execute(f"ALTER TABLE subject_trials ADD COLUMN {column} {definition}")
        active_query = """SELECT id, session, workflow, started, browsed, saved_steps, reuse, subject, finished
                          FROM subject_trials WHERE finished IS NULL OR feedback_pending=1
                          ORDER BY id DESC LIMIT 1"""
        active = db.execute(active_query).fetchone()

    session = tk.StringVar(window)
    workflow = tk.StringVar(window, value="PhotoClassifier")
    browsed = tk.StringVar(window)
    saved_steps = tk.StringVar(window)
    subject = tk.StringVar(window)
    reuse = tk.StringVar(window, value="未回答")
    status = tk.StringVar(window)
    detail = tk.StringVar(window)
    fields = (("拍摄场次", ttk.Entry(box, textvariable=session)),
              ("这次用的流程", ttk.Combobox(box, state="readonly", values=("PhotoClassifier", "平时的 Lightroom 流程"), textvariable=workflow)),
              ("实际翻看的张数", ttk.Entry(box, textvariable=browsed)),
              ("省掉或增加的操作", ttk.Entry(box, textvariable=saved_steps)),
              ("下次愿意再用", ttk.Combobox(box, state="readonly", values=("未回答", "愿意", "不愿意", "不确定"), textvariable=reuse)),
              ("想修的分组或题材", ttk.Entry(box, textvariable=subject)))
    ttk.Label(box, text="从打开素材开始，到 Lightroom 中可以修第一批照片时结束。").grid(row=0, columnspan=2, sticky="w", pady=(0, 8))
    for row, (label, field) in enumerate(fields, 1):
        ttk.Label(box, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8))
        field.grid(row=row, column=1, sticky="ew", pady=2)
    ttk.Label(box, textvariable=status, wraplength=490).grid(row=7, columnspan=2, sticky="w", pady=8)
    history = tk.Listbox(box, width=62, height=4)
    history.grid(row=9, columnspan=2, sticky="ew", pady=(10, 0))
    ttk.Label(box, textvariable=detail, wraplength=490, justify="left").grid(row=10, columnspan=2, sticky="w")
    notes = []

    def show_detail(_event=None):
        index = history.curselection()
        detail.set(notes[index[0]] if index else "")

    history.bind("<<ListboxSelect>>", show_detail)

    def refresh_history():
        history.delete(0, "end")
        notes.clear()
        with closing(sqlite3.connect(app.db_path)) as db:
            for name, flow, start, end, count, topic, steps, again, outcome in db.execute(
                """SELECT session,workflow,started,finished,browsed,subject,saved_steps,reuse,outcome FROM subject_trials
                   WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 10"""
            ):
                result = "已可修图" if outcome == "ready" else "未选到照片"
                history.insert("end", f"{name} · {flow} · {result} · {round(end-start)} 秒 · 翻看 {count if count is not None else '未填'} 张")
                notes.append(f"想修的题材　{topic or '未填'}\n省掉或增加的操作　{steps or '未填'}\n下次再用　{again or '未回答'}")
        if notes:
            history.selection_set(0)
        show_detail()

    def sync(*, restore_answers=True):
        begin.configure(state="disabled" if active else "normal")
        stopped = active is not None and active[8] is not None
        finish.configure(state="normal" if active else "disabled", text="保存试用反馈" if stopped else "已能在 Lightroom 修图，结束计时")
        no_selection.configure(state="normal" if active and not stopped else "disabled")
        fields[0][1].configure(state="disabled" if active else "normal")
        fields[1][1].configure(state="disabled" if active else "readonly")
        if active:
            _, name, flow, start, count, steps, again, topic, end = active
            session.set(name)
            workflow.set(flow)
            if restore_answers:
                browsed.set("" if count is None else str(count))
                saved_steps.set(steps or "")
                reuse.set(again or "未回答")
                subject.set(topic or "")
            stamp = datetime.fromtimestamp(start).strftime("%m-%d %H:%M:%S")
            status.set(f"已停止计时，共 {round(end-start)} 秒。可以补填反馈，再点保存。" if stopped else
                       f"开始于 {stamp} · 在 Lightroom 能修图时先结束计时，反馈可稍后填写。")
        refresh_history()

    def begin_trial():
        nonlocal active
        name = session.get().strip()
        if not name:
            status.set("请填一个能区分这次拍摄的名称。")
            return
        with closing(sqlite3.connect(app.db_path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            active = db.execute(active_query).fetchone()
            if active is None:
                started = time()
                db.execute("INSERT INTO subject_trials(session,workflow,started) VALUES(?,?,?)", (name, workflow.get(), started))
                active = db.execute(active_query).fetchone()
        sync()

    def count_value():
        number = browsed.get().strip()
        if number and (not number.isascii() or not number.isdecimal() or len(number) > 9):
            raise ValueError("翻看张数请填非负整数，也可以留空。")
        return int(number) if number else None

    def draft_values():
        try:
            count = count_value()
        except ValueError:
            count = None
        return count, saved_steps.get().strip(), reuse.get(), subject.get().strip()

    def save_draft(event):
        if event.widget != window or not active:
            return
        with closing(sqlite3.connect(app.db_path)) as db, db:
            db.execute("""UPDATE subject_trials SET browsed=?, saved_steps=?, reuse=?, subject=?
                          WHERE id=? AND (finished IS NULL OR feedback_pending=1)""",
                       (*draft_values(), active[0]))

    window.bind("<Destroy>", save_draft)

    def finish_trial(outcome="ready"):
        nonlocal active
        if not active:
            return
        if active[8] is None:
            # Capture the Lightroom endpoint before asking the photographer for feedback.
            done = time()
            with closing(sqlite3.connect(app.db_path)) as db, db:
                db.execute("""UPDATE subject_trials SET finished=?, outcome=?, feedback_pending=1,
                              browsed=?, saved_steps=?, reuse=?, subject=? WHERE id=? AND finished IS NULL""",
                           (done, outcome, *draft_values(), active[0]))
                active = db.execute(active_query).fetchone()
            sync(restore_answers=False)
            return
        try:
            count = count_value()
        except ValueError as exc:
            status.set(str(exc))
            return
        with closing(sqlite3.connect(app.db_path)) as db, db:
            db.execute("""UPDATE subject_trials SET browsed=?, saved_steps=?, reuse=?, subject=?, feedback_pending=0
                          WHERE id=? AND feedback_pending=1""",
                       (count, saved_steps.get().strip(), reuse.get(), subject.get().strip(), active[0]))
        status.set(f"已保存本次试用，用时 {round(active[8]-active[3])} 秒。")
        active = None
        sync()

    begin = ttk.Button(box, text="开始计时", command=begin_trial)
    begin.grid(row=8, column=0, sticky="w")
    finish = ttk.Button(box, text="已能在 Lightroom 修图，结束计时", command=finish_trial)
    finish.grid(row=8, column=1, sticky="w")
    no_selection = ttk.Button(box, text="结束，本次未选到照片", command=lambda: finish_trial("no_selection"))
    no_selection.grid(row=8, column=2, sticky="w", padx=(8, 0))
    sync()
    return window
