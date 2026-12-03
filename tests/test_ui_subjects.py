"""Exercise the desktop subject workflow through its normal windows and buttons."""
import time
import tkinter as tk
import weakref
from dataclasses import replace
from threading import Event

import pytest

from src import desktop_subjects as engine
from src import ui_subjects as ui
from src.gui import PhotoClassifierApp
from src.photo_export import export_photos, name_export_groups
from src.ui_export import PhotoExportDialog
from src.ui_thumbnail import PreviewCanvas
from test_database import make_info


def wait_until(root, condition):
    deadline = time.monotonic() + 8
    while not condition() and time.monotonic() < deadline:
        root.update()
        time.sleep(.01)
    assert condition()


@pytest.fixture
def app(tk_root, tmp_path):
    window = tk.Toplevel(tk_root)
    window.withdraw()
    app = PhotoClassifierApp(window, tmp_path / "catalog.db")
    yield app
    app._on_close()


@pytest.fixture
def shoot(tmp_path, app):
    Image = pytest.importorskip("PIL.Image")
    folder = tmp_path / "photos"
    raw = folder / "RAW" / "a.NEF"
    raw.parent.mkdir(parents=True)
    raw.write_bytes(b"original raw")
    jpeg = folder / "JPEG" / "a.JPG"
    jpeg.parent.mkdir()
    captures = []
    for i, path in enumerate((jpeg, jpeg.with_name("b.JPG"), jpeg.with_name("c.JPG"))):
        with Image.new("RGB", (64, 48), (i * 40, 90, 100)) as photo:
            photo.save(path)
        info = make_info(path, category="jpeg")
        files = (make_info(raw), info) if i == 0 else (info,)
        captures.append(engine.Capture(files, thumbnail=path.read_bytes(), preview=info))
    app.db.add_folder(folder)
    app.db.upsert_many(info for shot in captures for info in shot.files)
    groups = (engine.Group("one", "湖边", "fine", (0, 1, 2), (0, 2)),) + tuple(
        engine.Group(f"other-{i}", f"其他组 {i}", "broad", (0,), (0,)) for i in range(ui.PAGE_SIZE))
    return engine.OverviewSnapshot(folder, "done", 3, 3, captures=tuple(captures), groups=groups,
                                   near_pairs=((0, 1),))


def test_model_loading_does_not_publish_an_empty_subject_card(app, shoot):
    from src.subject_feedback import SubjectFeedback

    unanalyzed = tuple(engine.Capture(shot.files) for shot in shoot.captures)
    loading = replace(shoot, stage="models", done=0, groups=(), captures=unanalyzed)
    assert ui.display_groups(loading, SubjectFeedback(app.db_path, shoot.folder)) == []
    classified = replace(shoot.groups[0], id="pending", kind="pending", members=(0,), representatives=(0,))
    partial = replace(shoot, stage="cancelled", done=1, captures=(shoot.captures[0], *unanalyzed[1:]), groups=(classified,))
    assert [(g.id, g.members) for g in ui.display_groups(partial, SubjectFeedback(app.db_path, shoot.folder))] == [
        ("pending", (0,)), ("unprocessed", (1, 2)),
    ]


def open_shoot(app, shoot, monkeypatch, runner):
    monkeypatch.setattr(engine, "run_overview", runner)
    monkeypatch.setattr(ui.filedialog, "askdirectory", lambda **options: str(shoot.folder))
    app.btn_subjects.invoke()
    return app.subject_window


@pytest.mark.parametrize("disappears", [False, True])
def test_open_partial_group_can_refresh_after_analysis(app, shoot, monkeypatch, disappears):
    finish = Event()
    partial = replace(shoot, stage="analysis", done=1, groups=(replace(shoot.groups[0], members=(0,), representatives=(0,)),))

    def analyze(_db, folder, *, on_update, cancelled):
        on_update(partial)
        assert finish.wait(timeout=8)
        return replace(shoot, groups=shoot.groups[1:]) if disappears else shoot

    window = open_shoot(app, shoot, monkeypatch, analyze)
    try:
        wait_until(app.root, lambda: window.snapshot is partial)
        window.card_buttons.winfo_children()[0].invoke()
        window.toggle_focus()
        assert window.selected == {0}
    finally:
        finish.set()
    wait_until(app.root, lambda: window.worker is None)
    assert window.group.members == (0,) and window.update_group_button.winfo_manager()
    window.update_group_button.invoke()
    if disappears:
        assert window.group is None and not any(g.id == "one" for g in window.groups)
    else:
        assert window.group.members == (0, 1, 2) and window.selected == {0} and window.focused == 0


def test_overview_browse_pick_export_and_correct(app, shoot, monkeypatch, tmp_path):
    window = open_shoot(app, shoot, monkeypatch, lambda *args, **options: shoot)
    wait_until(app.root, lambda: window.worker is None)
    assert len(window.card_buttons.winfo_children()) == ui.PAGE_SIZE
    window.next_button.invoke()
    assert len(window.card_buttons.winfo_children()) == 1
    window.prev_button.invoke()
    window.card_buttons.winfo_children()[0].invoke()
    assert window.visible == [0, 2]
    window.toggle_focus()
    assert window.selected == {0, 1}
    window.fold_button.invoke()
    assert window.visible == [0, 1, 2]
    window.move(1)
    window.toggle_focus()
    window.fold_button.invoke()
    assert window.gallery._partial_selection == {"0"}
    assert window.focused == 0

    paired = tuple(file.path for file in shoot.captures[0].files)
    located = []
    monkeypatch.setattr(app, "_reveal_path", located.append)
    for index in range(2):
        window.reveal.invoke(index)
    assert tuple(located) == paired
    window.preview()
    preview = next(child for child in window.winfo_children() if isinstance(child, tk.Toplevel))
    canvas = next(child for child in preview.winfo_children() if isinstance(child, PreviewCanvas))
    wait_until(app.root, lambda: canvas._thumbnail_source is not None)
    preview.destroy()
    window.pick_button.invoke()
    assert app.db.pick_list_paths(window.lists[window.pick_target.get()]) == {str(path) for path in paired}

    window.export()
    dialog = next(child for child in app.root.winfo_children() if isinstance(child, PhotoExportDialog))
    assert dialog._groups["selected"] == (paired,)
    assert len(dialog._groups["results"]) == 3
    destination = tmp_path / "for-lightroom"
    destination.mkdir()
    dialog._folder = destination
    dialog._naming.set("numbered")
    dialog._prefix.set("lake")
    dialog._action.invoke()
    wait_until(app.root, lambda: not dialog._running)
    assert (destination / "lake_00001.NEF").read_bytes() == paired[0].read_bytes()
    assert (destination / "lake_00001.JPG").read_bytes() == paired[1].read_bytes()
    export_scope = weakref.ref(dialog._scope)
    dialog._close_button.invoke()
    assert export_scope() is None

    monkeypatch.setattr(ui.simpledialog, "askstring", lambda *args, **options: "湖边精选")
    window.rename_button.invoke()
    window.feedback_button.invoke()
    assert window.group.members == (1, 2)
    assert window.selected == set()
    fold_option = weakref.ref(window.fold)
    window.close()
    assert fold_option() is None
    app.btn_subjects.invoke()
    reopened = app.subject_window
    wait_until(app.root, lambda: reopened.worker is None)
    groups = {group.id: group for group in reopened.groups}
    assert groups["one"].name == "湖边精选"
    assert groups["one"].members == (1, 2)
    assert groups[ui.REMOVED].members == (0,)
    assert groups["other-0"].members == (0,)


def test_cancellation_pending_members_retry_and_trial_entry(app, shoot, monkeypatch):
    pending = replace(shoot.captures[2], preview=None, thumbnail=None)
    partial = replace(shoot, stage="analysis", done=2, captures=(*shoot.captures[:2], pending),
                      groups=(replace(shoot.groups[0], members=(0, 1), representatives=(0,)),))
    runs = []

    def analyze(_db, folder, *, on_update, cancelled):
        runs.append(folder)
        if len(runs) == 1:
            on_update(partial)
            deadline = time.monotonic() + 8
            while not cancelled() and time.monotonic() < deadline:
                time.sleep(.01)
            return replace(partial, stage="cancelled")
        if len(runs) == 2:
            raise FileNotFoundError("素材文件夹已断开")
        return replace(shoot, reused=2)

    window = open_shoot(app, shoot, monkeypatch, analyze)
    wait_until(app.root, lambda: window.snapshot is partial)
    assert len(window.groups) == 1
    window.run_button.invoke()
    wait_until(app.root, lambda: window.worker is None)
    assert window.groups[-1].members == (2,)
    assert window.groups[-1].name == "尚待分析"
    window.card_buttons.winfo_children()[-1].invoke()
    assert window.visible == [2]
    window.run_button.invoke()
    wait_until(app.root, lambda: window.worker is None)
    assert "已断开" in window.status.cget("text")
    window.run_button.invoke()
    wait_until(app.root, lambda: window.worker is None)
    assert "复用 2" in window.status.cget("text")
    assert runs == [shoot.folder] * 3
    app.library_menu.invoke("记录试用…")
    assert app._subject_trial_window.title() == "记录选片试用"
    app.library_menu.invoke("准备题材模型…")
    assert any(isinstance(w, tk.Toplevel) and w.title() == "准备题材模型" for w in app.root.winfo_children())


def test_export_to_either_member_folder_keeps_both_originals(shoot):
    paired = tuple(file.path for file in shoot.captures[0].files)
    for path in paired:
        result = export_photos(tuple(name_export_groups((paired,), "new")), path.parent)
        assert [row.status for row in result.outcomes] == ["skipped", "skipped"]
        assert not list(path.parent.glob("new_*"))


@pytest.mark.parametrize(("done", "total", "caption"), [
    (2, 8, "已扫描文件 2 / 8"), (0, 0, "可继续扫描此文件夹"),
])
def test_cancelled_scan_reports_files(app, shoot, monkeypatch, done, total, caption):
    stopped = engine.OverviewSnapshot(shoot.folder, "scan_cancelled", done=done, total=total)
    window = open_shoot(app, shoot, monkeypatch, lambda *args, **options: stopped)
    wait_until(app.root, lambda: window.worker is None)
    assert caption in window.status.cget("text")
    assert window.groups == []
    assert window.run_button.cget("text") == "继续 / 重试"
