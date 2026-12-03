"""Desktop overview and selection of the subjects in one photo folder."""
from __future__ import annotations

import queue
import threading
import tkinter as tk
from dataclasses import dataclass, replace
from io import BytesIO
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from src.ui_export import PhotoExportDialog
from src.ui_gallery import GalleryPhoto, PhotoGallery
from src.ui_theme import BORDER_SOFT, CARD_BG, INPUT_BG, PANEL_BG, TEXT, TEXT_SUB, WIN_BG
from src.ui_thumbnail import PreviewCanvas

PAGE_SIZE = 8
REMOVED = "user:removed"


@dataclass(frozen=True)
class DisplayGroup:
    id: str
    name: str
    kind: str
    members: tuple[int, ...]
    representatives: tuple[int, ...]


def display_groups(snapshot, feedback):
    groups = [DisplayGroup(g.id, g.name, g.kind, g.members, g.representatives) for g in snapshot.groups]
    if snapshot.stage == "cancelled":
        pending = tuple(i for i, shot in enumerate(snapshot.captures) if shot.preview is None and not shot.error)
        if pending:
            groups.append(DisplayGroup("unprocessed", "尚待分析", "unprocessed", pending, ()))
    if not groups or not feedback.has_changes():
        return groups
    paths = {g.id: tuple(snapshot.captures[i].files[0].path for i in g.members) for g in groups}
    edits = feedback.apply_groups(paths)
    result = []
    removed = set()
    for group in groups:
        if group.id in edits:
            name, excluded = edits[group.id]
            members = tuple(i for i, p in zip(group.members, paths[group.id]) if p not in excluded)
            removed.update(set(group.members).difference(members))
            if not members:
                continue
            covers = tuple(i for i in group.representatives if i in members)
            group = replace(group, name=name or group.name, members=members, representatives=covers or members[:1])
        result.append(group)
    if removed:
        members = tuple(sorted(removed))
        result.append(DisplayGroup(REMOVED, "已移出分组", "removed", members, members[:1]))
    return result


def folded_rows(members, near_pairs):
    """Fold connected near frames only along edges inside the current group."""
    parents = {i: i for i in members}

    def root(i):
        while parents[i] != i:
            parents[i] = parents[parents[i]]
            i = parents[i]
        return i

    for left, right in near_pairs:
        if left in parents and right in parents:
            parents[root(right)] = root(left)
    rows = {}
    for i in members:
        rows.setdefault(root(i), []).append(i)
    return [tuple(row) for row in rows.values()]


def open_subject_overview(app):
    if app.subject_window is not None:
        app.subject_window.lift()
        app.subject_window.focus_set()
        return
    folder = filedialog.askdirectory(parent=app.root, title="选择这次拍摄的文件夹", mustexist=True)
    if folder:
        app.subject_window = SubjectWindow(app, Path(folder))


def _analyze(db_path, folder, messages, cancel):
    try:
        from src.desktop_subjects import run_overview

        result = run_overview(db_path, folder, on_update=lambda s: messages.put(("update", s)),
                              cancelled=cancel.is_set)
    except Exception as exc:
        messages.put(("error", str(exc)))
    else:
        messages.put(("finish", result))


def _covers(parent, captures, indices):
    available = [captures[i].thumbnail for i in indices if captures[i].thumbnail][:3]
    if not available:
        return None
    from PIL import Image, ImageTk

    width, height = 248, 72
    cell = width // len(available)
    with Image.new("RGB", (width, height), CARD_BG) as strip:
        for position, data in enumerate(available):
            try:
                with Image.open(BytesIO(data)) as picture:
                    picture.thumbnail((cell - 3, height), Image.Resampling.LANCZOS)
                    strip.paste(picture, (position * cell + (cell - picture.width) // 2, (height - picture.height) // 2))
            except OSError:
                continue
        return ImageTk.PhotoImage(strip, master=parent)


class SubjectWindow(tk.Toplevel):
    def __init__(self, app, folder):
        super().__init__(app.root)
        self.app = app
        self.title("看看这批照片")
        self.configure(bg=WIN_BG)
        self.geometry(f"{min(1090, self.winfo_screenwidth()-30)}x{min(760,self.winfo_screenheight()-90)}")
        self.minsize(670, 460)
        self._job = None
        self.worker = self.snapshot = self.group = None
        self.cancel = threading.Event()
        self.groups = []
        self.page = 0
        self.selected = set()
        self.focused = None
        self.fold = tk.BooleanVar(self, True)
        self._build()
        self.bind("<Destroy>", self._destroyed)
        self.protocol("WM_DELETE_WINDOW", self.close)
        self.start(folder)

    def _build(self):
        button = self.app._button
        bar = tk.Frame(self, bg=PANEL_BG)
        bar.pack(fill="x")
        self.title_label = tk.Label(bar, bg=PANEL_BG, fg=TEXT, font=self.app._font(13, bold=True), anchor="w")
        self.title_label.pack(side="left", fill="x", expand=True, padx=14, pady=8)
        self.change_button = button(bar, "换文件夹", self.change_folder)
        self.change_button.pack(side="right", padx=8)
        self.model_button = button(bar, "准备模型", self.setup_models)
        self.model_button.pack(side="right")
        self.run_button = button(bar, "取消分析", self.cancel_run)
        self.run_button.pack(side="right", padx=6)
        self.status = tk.Label(self, bg=WIN_BG, fg=TEXT_SUB, anchor="w", justify="left", wraplength=870)
        self.status.pack(fill="x", padx=16, pady=(8, 2))
        self.progress = ttk.Progressbar(self, mode="determinate")
        self.progress.pack(fill="x", padx=16, pady=(0, 6))
        self.cards = tk.Frame(self, bg=WIN_BG)
        self.cards.pack(fill="both", expand=True, padx=10)
        self.card_buttons = tk.Frame(self.cards, bg=WIN_BG)
        self.card_buttons.pack(fill="both", expand=True)
        self.pager = tk.Frame(self.cards, bg=WIN_BG)
        self.pager.pack(fill="x", side="bottom", padx=6, pady=8)
        self.page_label = tk.Label(self.pager, bg=WIN_BG, fg=TEXT_SUB)
        self.page_label.pack(side="left")
        self.next_button = button(self.pager, "更多分组 →", lambda: self.turn_page(1))
        self.next_button.pack(side="right")
        self.prev_button = button(self.pager, "← 上一页", lambda: self.turn_page(-1))
        self.prev_button.pack(side="right", padx=6)
        self.details = tk.Frame(self, bg=WIN_BG)
        header = tk.Frame(self.details, bg=WIN_BG)
        header.pack(fill="x", padx=12, pady=6)
        button(header, "← 全部分组", self.back).pack(side="left")
        self.group_title = tk.Label(header, bg=WIN_BG, fg=TEXT, font=self.app._font(12, bold=True))
        self.group_title.pack(side="left", padx=10)
        self.update_group_button = button(header, "更新分组", self.update_open_group)
        self.rename_button = button(header, "整组改名", self.rename_group)
        self.rename_button.pack(side="right")
        self.fold_button = tk.Checkbutton(
            header, text="折叠近似帧", variable=self.fold, command=self.show_members, bg=WIN_BG,
            fg=TEXT_SUB, activebackground=WIN_BG, activeforeground=TEXT, selectcolor=INPUT_BG,
        )
        self.fold_button.pack(side="right", padx=8)
        self._build_member_actions()
        area = tk.Frame(self.details, bg=WIN_BG)
        area.pack(fill="both", expand=True)
        self.gallery = PhotoGallery(area, self.app._font(9))
        scroll = ttk.Scrollbar(area, orient="vertical", command=self.gallery.scroll)
        self.gallery.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.gallery.pack(fill="both", expand=True)
        self.gallery.bind("<Button-1>", self._click)
        self.gallery.bind("<Control-Button-1>", lambda e: self._click(e, toggle=True))
        self.gallery.bind("<Double-Button-1>", self._double_click)
        self.gallery.bind("<Return>", lambda _e: self.preview())
        self.gallery.bind("<space>", lambda _e: self.toggle_focus())
        self.gallery.bind("<Left>", lambda _e: self.move(-1))
        self.gallery.bind("<Right>", lambda _e: self.move(1))
        self.gallery.bind("<Up>", lambda _e: self.move(-self.gallery.columns))
        self.gallery.bind("<Down>", lambda _e: self.move(self.gallery.columns))

    def _build_member_actions(self):
        button = self.app._button
        actions = tk.Frame(self.details, bg=PANEL_BG)
        actions.pack(side="bottom", fill="x")
        pick = tk.Frame(actions, bg=PANEL_BG)
        pick.pack(side="bottom", fill="x", padx=12, pady=(2, 8))
        self.pick_target = ttk.Combobox(pick, state="readonly", width=18, style="PickList.TCombobox",
                                        postcommand=self._refresh_lists)
        self.pick_target.pack(side="left")
        self.pick_button = button(pick, "加入清单", self.pick, primary=True)
        self.pick_button.pack(side="left", padx=6)
        button(pick, "导出…", self.export).pack(side="left")
        self.feedback_button = button(pick, "这张不属于本组", self.exclude)
        self.feedback_button.pack(side="right")
        self.member_status = tk.Label(actions, bg=PANEL_BG, fg=TEXT_SUB, anchor="w", justify="left")
        self.member_status.pack(side="top", fill="x", padx=12, pady=(4, 0))
        row = tk.Frame(actions, bg=PANEL_BG)
        row.pack(fill="x", padx=12, pady=4)
        self.select_all_button = button(row, "全选本组", self.select_all)
        self.select_all_button.pack(side="left")
        button(row, "预览", self.preview).pack(side="left", padx=6)
        self.reveal_button, self.reveal = self.app._menu_button(row, "定位原片 ▾")
        self.reveal_button.pack(side="left")

    def start(self, folder):
        from src.subject_feedback import SubjectFeedback
        if self.worker is not None:
            return
        self.folder = Path(folder).resolve()
        self.feedback = SubjectFeedback(self.app.db_path, self.folder)
        self.snapshot = self.group = None
        self.groups = []
        self.page = 0
        self.back()
        self.title_label.config(text=self.folder.name or str(self.folder))
        self.status.config(text=f"正在扫描　{self.folder}")
        self.progress.configure(value=0)
        self.run_button.config(text="取消分析", state="normal", command=self.cancel_run)
        self.model_button.config(state="disabled")
        self.change_button.config(state="disabled")
        self.cancel = threading.Event()
        self.messages = queue.Queue()
        self.worker = threading.Thread(target=_analyze, args=(self.app.db_path, self.folder, self.messages, self.cancel),
                                       daemon=True)
        self.worker.start()
        self._job = self.after(80, self._poll)

    def _poll(self):
        self._job = None
        latest = end = None
        while True:
            try:
                kind, value = self.messages.get_nowait()
            except queue.Empty:
                break
            if kind == "error":
                end = kind, value
            else:
                latest = value
                if kind == "finish":
                    end = kind, value
        if latest is not None:
            old_groups = self.snapshot.groups if self.snapshot is not None else None
            old_stage = self.snapshot.stage if self.snapshot is not None else None
            self.snapshot = latest
            if old_groups is not latest.groups or old_stage != latest.stage:
                if self.group is None:
                    self.render_cards()
                else:
                    self.offer_group_update()
            captions = {"scan":"扫描文件", "models":"准备识别模型", "analysis":"分析拍摄",
                        "done":"分析完成", "cancelled":"已取消"}
            caption = captions.get(latest.stage, latest.stage)
            text = f"{caption}　{latest.done:,} / {latest.total:,}"
            if latest.stage == "scan_cancelled":
                text = (f"扫描已取消　已扫描文件 {latest.done:,} / {latest.total:,}"
                        if latest.total else "扫描已取消，可继续扫描此文件夹")
            if latest.stage == "done" and not latest.total:
                text = "此文件夹没有可分析的照片"
            if latest.reused:
                text += f"　复用 {latest.reused:,}"
            if latest.failed:
                text += f"　失败 {latest.failed:,}"
            if latest.stage in ("analysis", "cancelled") and latest.total > latest.done:
                text += f"　尚待分析 {latest.total - latest.done:,}"
            if latest.issues:
                text += f"　{latest.issues[0]}"
            self.status.config(text=text)
            self.progress.configure(maximum=max(latest.total,1), value=latest.done)
        if end is None:
            self._job = self.after(100, self._poll)
            return
        kind, value = end
        self.worker = None
        self.run_button.config(text="重新分析" if kind == "finish" and value.stage == "done" else "继续 / 重试",
                               state="normal", command=lambda: self.start(self.folder))
        self.change_button.config(state="normal")
        self.model_button.config(state="normal")
        if kind == "error":
            progress = ""
            if self.snapshot is not None and self.snapshot.total:
                unit = "个文件" if self.snapshot.stage == "scan" else "次拍摄"
                progress = f"　已处理 {self.snapshot.done:,} / {self.snapshot.total:,} {unit}"
            self.status.config(text=f"分析暂停{progress}　{value}")
        self.app.refresh_library()
        self.app.refresh_results()

    def cancel_run(self):
        self.cancel.set()
        self.status.config(text="正在停止，已完成的分析可继续使用")
        self.run_button.config(state="disabled")

    def change_folder(self):
        folder = filedialog.askdirectory(parent=self, title="选择这次拍摄的文件夹", mustexist=True)
        if folder:
            self.start(folder)

    def setup_models(self):
        from src.ui_subject_models import open_model_setup
        open_model_setup(self.app, on_ready=lambda: self.start(self.folder) if self.winfo_exists() else None)

    def back(self):
        self.group = None
        self.selected.clear()
        self.details.pack_forget()
        self.cards.pack(fill="both", expand=True, padx=10)
        self.render_cards()

    def turn_page(self, step):
        self.page += step
        self.render_cards()

    def render_cards(self):
        self.groups = display_groups(self.snapshot, self.feedback) if self.snapshot is not None else []
        pages = max(1, (len(self.groups)+PAGE_SIZE-1)//PAGE_SIZE)
        self.page = max(0, min(self.page, pages-1))
        self.page_label.config(text=f"{len(self.groups):,} 个分组　{self.page+1} / {pages}" if self.groups else "")
        self.prev_button.config(state="normal" if self.page else "disabled")
        self.next_button.config(state="normal" if self.page+1 < pages else "disabled")
        for widget in self.card_buttons.winfo_children():
            widget.destroy()
        self._images = []
        for column in range(2):
            self.card_buttons.columnconfigure(column, weight=1, uniform="subject-cards")
        for j, group in enumerate(self.groups[self.page*PAGE_SIZE:(self.page+1)*PAGE_SIZE]):
            cover = _covers(self, self.snapshot.captures, group.representatives)
            self._images.append(cover)
            card = tk.Button(self.card_buttons, text=f"{group.name}　{len(group.members):,} 次拍摄",
                             image=cover or "", compound="top", bg=CARD_BG, fg=TEXT, activebackground=INPUT_BG,
                             activeforeground=TEXT, relief="flat", bd=0, highlightthickness=1,
                             highlightbackground=BORDER_SOFT, font=self.app._font(10, bold=True),
                             command=lambda g=group: self.open_group(g), cursor="hand2")
            card.grid(row=j//2, column=j%2, sticky="nsew", padx=4, pady=3)
            self.card_buttons.rowconfigure(j//2, weight=1)

    def open_group(self, group):
        self.group = group
        # Keep the visible capture indices and corrections bound to the same snapshot
        # while the background worker produces more groups.
        self.member_snapshot = self.snapshot
        self.update_group_button.pack_forget()
        self.selected.clear()
        self.focused = group.members[0]
        self.cards.pack_forget()
        self.details.pack(fill="both", expand=True)
        self._refresh_lists()
        self.show_members()
        self.gallery.focus_set()

    def latest_open_group(self):
        return next((g for g in display_groups(self.snapshot, self.feedback) if g.id == self.group.id), None)

    def offer_group_update(self):
        current = self.latest_open_group()
        if current == self.group:
            # Membership did not change. Picking and preview remain valid.
            self.update_group_button.pack_forget()
            return
        label = f"显示最新 {len(current.members):,} 张" if current else "分组已调整，查看总览"
        self.update_group_button.configure(text=label)
        self.update_group_button.pack(side="left", padx=4)

    def update_open_group(self):
        current = self.latest_open_group()
        if current is None:
            self.back()
            return
        self.member_snapshot = self.snapshot
        self.group = current
        self.selected.intersection_update(current.members)
        if self.focused not in current.members:
            self.focused = current.members[0]
        self.update_group_button.pack_forget()
        self.show_members()

    def _refresh_lists(self):
        prior = self.pick_target.get()
        self.lists = {p.name:p.id for p in self.app.db.list_pick_lists(project_id=self.app._project_id)}
        self.pick_target.config(values=tuple(self.lists))
        active = self.app._pick_lists.get(self.app._active_pick_id)
        self.pick_target.set(prior if prior in self.lists else
                             (active.name if active and active.name in self.lists else next(iter(self.lists), "")))
        self.pick_button.config(state="normal" if self.lists else "disabled")

    def show_members(self):
        group = self.group
        if group is None:
            return
        self.group_title.config(text=f"{group.name}　{len(group.members):,} 次拍摄")
        self.rename_button.config(state="normal" if group.kind in ("fine","broad","similar") else "disabled")
        runs = folded_rows(group.members, self.member_snapshot.near_pairs)
        self.fold_button.config(state="normal" if len(runs) < len(group.members) else "disabled")
        if not self.fold.get():
            runs = [(i,) for i in group.members]
        self.runs = {r[0]: r for r in runs}
        self.visible = list(self.runs)
        if self.focused not in self.visible:
            self.focused = next((r[0] for r in runs if self.focused in r), self.visible[0])
        tiles = []
        for run in runs:
            i = run[0]
            shot = self.member_snapshot.captures[i]
            info = shot.preview or shot.files[0]
            status = f"近似 {len(run)} 张" if len(run)>1 else ("RAW+JPEG" if len(shot.files)==2 else "")
            tiles.append(GalleryPhoto(info, status=status, iid=str(i), thumbnail=shot.thumbnail))
        self.gallery.show_photos(tiles, "")
        self._selection()

    def _selection(self):
        full, partial = set(), set()
        for tile, members in self.runs.items():
            selected = len(self.selected.intersection(members))
            if selected == len(members):
                full.add(str(tile))
            elif selected:
                partial.add(str(tile))
        self.gallery.show_selection(str(self.focused), full, partial)
        shot = self.member_snapshot.captures[self.focused]
        detail = " · ".join(f.file_name for f in shot.files)
        text = f"已勾选 {len(self.selected):,} 次拍摄" if self.selected else f"当前照片　{detail}"
        if shot.error:
            text += f"　{shot.error}"
        self.member_status.config(text=text)
        self.select_all_button.config(text="取消全选" if len(self.selected)==len(self.group.members) else "全选本组")
        self.feedback_button.config(state="normal" if self.group.kind in ("fine","broad","similar") else "disabled")
        self.reveal.delete(0, "end")
        for info in shot.files:
            self.reveal.add_command(label=info.file_name, command=lambda p=info.path: self.app._reveal_path(p))

    def _click(self, event, toggle=False):
        tile, checkbox = self.gallery.hit(event.x,event.y)
        if tile:
            self.focused = int(tile)
            if toggle or checkbox:
                self.toggle_focus()
            else:
                self._selection()
            self.gallery.focus_set()
        return "break"

    def _double_click(self, event):
        tile, checkbox = self.gallery.hit(event.x,event.y)
        if tile and not checkbox:
            self.focused = int(tile)
            self._selection()
            self.preview()
        return "break"

    def move(self, step):
        pos = self.visible.index(self.focused)
        self.focused = self.visible[max(0,min(len(self.visible)-1,pos+step))]
        self.gallery.see_photo(str(self.focused))
        self._selection()
        return "break"

    def toggle_focus(self):
        members = self.runs[self.focused]
        if self.selected.issuperset(members):
            self.selected.difference_update(members)
        else:
            self.selected.update(members)
        self._selection()
        return "break"

    def select_all(self):
        self.selected = set() if len(self.selected)==len(self.group.members) else set(self.group.members)
        self._selection()

    def preview(self):
        shot = self.member_snapshot.captures[self.focused]
        info = shot.preview or shot.files[0]
        viewer = tk.Toplevel(self)
        viewer.title(info.file_name)
        canvas = PreviewCanvas(viewer, (min(self.winfo_screenwidth()-100,1050),min(self.winfo_screenheight()-150,730)))
        canvas.pack(fill="both", expand=True)
        canvas.show_photo(info)
        viewer.bind("<Escape>", lambda _e: viewer.destroy())

    def _files(self, indices):
        return [info for i in self.group.members if i in indices for info in self.member_snapshot.captures[i].files]

    def pick(self):
        list_id = self.lists.get(self.pick_target.get())
        if list_id is None:
            return
        self.app.refresh_pick_lists()
        if list_id not in self.app._pick_lists:
            self._refresh_lists()
            self.member_status.config(text="原清单已移除，请重新选择清单")
            return
        self.app._change_pick_membership(list_id, self._files(self.selected or {self.focused}), add=True)
        self.member_status.config(text=f"已加入「{self.pick_target.get()}」")

    def export(self):
        groups = tuple(tuple(file.path for file in self.member_snapshot.captures[i].files)
                       for i in self.group.members)
        PhotoExportDialog(self.app, self._files(self.selected or {self.focused}), self._files(set(self.group.members)),
                          selected_first=True, results_label=f"题材分组「{self.group.name}」",
                          capture_groups=groups)

    def _edit_paths(self):
        original = next(g for g in self.member_snapshot.groups if g.id == self.group.id)
        return tuple(self.member_snapshot.captures[i].files[0].path for i in original.members)

    def rename_group(self):
        name = simpledialog.askstring("整组改名", "分组名称", initialvalue=self.group.name, parent=self)
        if name is not None:
            try:
                self.feedback.rename(self.group.id, self._edit_paths(), name)
            except ValueError as exc:
                messagebox.showwarning("整组改名", str(exc), parent=self)
                return
            self.group = replace(self.group, name=name.strip())
            self.show_members()
            self.offer_group_update()

    def exclude(self):
        path = self.member_snapshot.captures[self.focused].files[0].path
        self.feedback.exclude(self.group.id, self._edit_paths(), (path,))
        changed = next((g for g in display_groups(self.member_snapshot, self.feedback) if g.id==self.group.id), None)
        if changed is None:
            self.back()
            return
        self.selected.discard(self.focused)
        self.focused = changed.members[0]
        self.group = changed
        self.show_members()
        self.offer_group_update()

    def close(self):
        self.cancel.set()
        self.destroy()

    def _destroyed(self, event):
        if event.widget is self:
            self.cancel.set()
            if self._job is not None:
                self.after_cancel(self._job)
            self.fold = None
            self._images.clear()
            self.app.subject_window = None
