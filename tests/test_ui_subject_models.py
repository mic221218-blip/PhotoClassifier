from pathlib import Path
from threading import Event
from time import monotonic, sleep
import tkinter as tk
from types import SimpleNamespace

import pytest

from src import ui_subject_models as setup


@pytest.fixture
def app():
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(str(exc))
    root.withdraw()
    yield SimpleNamespace(root=root)
    root.destroy()


def wait_for(root, predicate):
    deadline = monotonic() + 6
    while not predicate() and monotonic() < deadline:
        root.update()
        sleep(0.01)
    assert predicate()


def test_checking_never_downloads_and_fixing_runtime_resumes_analysis(app, monkeypatch):
    monkeypatch.setattr(setup, "find_models", lambda: Path("verified"))
    monkeypatch.setattr(setup, "prepare_models", lambda *a, **kw: pytest.fail("Unexpected download"))
    def missing_runtime():
        raise RuntimeError("缺少 Pillow")
    monkeypatch.setattr(setup, "check_runtime", missing_runtime)
    resumed = []
    dialog = setup.open_model_setup(app)
    assert setup.open_model_setup(app, lambda: resumed.append(True)) is dialog
    wait_for(app.root, lambda: dialog.poll_job is None)
    assert "已就绪" in dialog.status.cget("text") and "Pillow" in dialog.runtime.cget("text")
    assert dialog.retry.winfo_manager() and not dialog.download.winfo_manager() and not resumed
    monkeypatch.setattr(setup, "check_runtime", lambda: None)
    dialog.retry.invoke()
    wait_for(app.root, lambda: bool(resumed))
    assert not dialog.winfo_exists()


def test_stopping_preparation_does_not_resume_the_overview(app, monkeypatch):
    def missing_assets():
        raise FileNotFoundError
    monkeypatch.setattr(setup, "find_models", missing_assets)
    monkeypatch.setattr(setup, "check_runtime", lambda: None)
    started, release = Event(), Event()
    def prepare(*args, **options):
        started.set()
        release.wait(timeout=4)
        return Path("prepared")
    monkeypatch.setattr(setup, "prepare_models", prepare)
    resumed = []
    dialog = setup.open_model_setup(app, lambda: resumed.append(True))
    wait_for(app.root, lambda: dialog.poll_job is None)
    assert dialog.download.winfo_manager() and dialog.local.winfo_manager()
    dialog.download.invoke()
    wait_for(app.root, started.is_set)
    dialog.cancel.invoke()
    release.set()
    wait_for(app.root, lambda: not dialog.winfo_exists())
    assert not resumed
