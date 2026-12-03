from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace
from contextlib import closing
import sqlite3

import pytest

from src import subject_models
from src.subject_feedback import SubjectFeedback
from src.subject_review import write_review


def test_review_form_keeps_named_denominator_and_stored_answers_separate_by_version(tmp_path):
    report = {"id": "test", "source_listing_sha256": "shoot", "spec": {"version": 1},
              "groups": [{"id": "architecture", "name_zh": "建筑"}, {"id": "pending", "name_zh": "待确认"}],
              "captures": [{"thumbnail": "thumbs/1.jpg", "groups": ["architecture"]},
                           {"thumbnail": None, "groups": ["pending"]}],
              "review_sample": [{"capture": 0, "strata": ["named_fine", "near_pair"]},
                                {"capture": 1, "strata": ["pending"]}]}
    def render():
        (tmp_path / "results.json").write_text(json.dumps(report), encoding="utf-8")
        return write_review(tmp_path, "甲 & 乙 <合影>").read_text(encoding="utf-8")
    page = render()
    assert page.count('data-named="1"') == page.count('data-named="0"') == 1
    assert "甲 &amp; 乙 &lt;合影&gt;" in page and 'src="thumbs/1.jpg"' in page and "预览不可用" in page
    def storage_key(html):
        return next(line for line in html.splitlines() if line.startswith("const storageKey"))
    assert storage_key(render()) == storage_key(page)
    report["spec"]["version"] = 2
    assert storage_key(render()) != storage_key(page)


def test_model_import_retries_only_incomplete_files_and_preserves_existing_data(tmp_path, monkeypatch):
    assets = tuple(subject_models.Asset(k, "", 1, sha256(k.encode()).hexdigest()) for k in ("a", "b"))
    monkeypatch.setattr(subject_models, "ASSETS", assets)
    source, dest = tmp_path / "source", tmp_path / "dest"
    source.mkdir()
    dest.mkdir()
    (source / "a").write_bytes(b"a")
    (source / "b").write_bytes(b"c")
    (dest / "b").write_bytes(b"old")
    with pytest.raises(ValueError):
        subject_models.prepare_models(dest, source=source)
    assert (dest / "b").read_bytes() == b"old"
    assert {p.name for p in dest.iterdir()} == {"a", "b"}
    (source / "a").unlink()
    (source / "b").write_bytes(b"b")
    with pytest.raises(InterruptedError):
        subject_models.prepare_models(dest, source=source, cancelled=lambda: True)
    subject_models.prepare_models(dest, source=source)
    assert all(subject_models.verified(dest, a) for a in assets)


def test_desktop_reuses_verified_model_hashes_but_checks_changed_files(tmp_path, monkeypatch):
    from src.desktop_subjects import _versions
    from src.subject_overview import Thresholds

    reads = []
    real_digest = subject_models.file_digest
    def count_reads(stream, algorithm):
        reads.append(Path(stream.name))
        return real_digest(stream, algorithm)
    monkeypatch.setattr(subject_models, "file_digest", count_reads)
    for asset in subject_models.ASSETS:
        path = tmp_path / asset.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"model")
        local_asset = subject_models.Asset(asset.path, "", 5, sha256(b"model").hexdigest())
        assert subject_models.verified(tmp_path, local_asset)
    previous = _versions(tmp_path, Thresholds())
    assert len(reads) == len(subject_models.ASSETS)
    reads[0].write_bytes(b"changed")
    current = _versions(tmp_path, Thresholds())
    assert current[0] != previous[0] and current[1] == previous[1]
    assert reads[len(subject_models.ASSETS):] == [reads[0]]


def test_feedback_matches_similar_group_after_cover_change_and_keeps_folder_scope(tmp_path):
    database = tmp_path / "photos.db"
    pics = tuple(tmp_path / f"{n}.jpg" for n in range(6))
    feedback = SubjectFeedback(database, tmp_path)
    feedback.rename("similar-one", pics[:3], "树林")
    feedback.exclude("similar-one", pics[:3], pics[:1])
    reopened = SubjectFeedback(database, tmp_path)
    assert reopened.for_group("similar-two", pics[:4]) == ("树林", {pics[0]})
    assert reopened.for_group("similar-three", pics[2:]) == (None, set())
    assert not SubjectFeedback(database, tmp_path / "another").has_changes()
    with pytest.raises(ValueError):
        reopened.exclude("similar-one", pics[:3], pics[4:])

    # Reusing the same first frame after regrouping must preserve both corrections.
    new_members = (pics[0], pics[4], pics[5])
    assert reopened.for_group("similar-one", new_members) == (None, set())
    reopened.rename("similar-one", new_members, "水面")
    assert reopened.for_group("similar-one", new_members) == ("水面", set())
    assert reopened.for_group("similar-one", iter(pics[:3])) == ("树林", {pics[0]})
    assert reopened.for_group("similar-ambiguous", (pics[0], pics[1], pics[4])) == (None, set())


def test_trial_timer_recovers_after_reopen_and_records_photographers_answers(tmp_path, monkeypatch, tk_root):
    import tkinter as tk
    from tkinter import ttk
    from src.ui_subject_trial import open_trial

    root = tk.Toplevel(tk_root)
    root.withdraw()
    app = SimpleNamespace(root=root, db_path=tmp_path / "trial.db")
    now = 1_800_000_000
    monkeypatch.setattr("src.ui_subject_trial.time", lambda: now)
    try:
        first = open_trial(app)
        panel, = first.winfo_children()
        def widget(frame, row, column):
            return frame.grid_slaves(row=row, column=column)[0]
        widget(panel, 1, 1).insert(0, "场次 A")
        widget(panel, 8, 0).invoke()
        widget(panel, 6, 1).insert(0, "沿江跑步")
        first.destroy()
        second = open_trial(app)
        panel, = second.winfo_children()
        assert widget(panel, 1, 1).get() == "场次 A"
        assert widget(panel, 6, 1).get() == "沿江跑步"
        now += 35
        widget(panel, 8, 1).invoke()
        second.destroy()
        third = open_trial(app)
        panel, = third.winfo_children()
        assert widget(panel, 8, 1).cget("text") == "保存试用反馈"
        now += 300
        widget(panel, 3, 1).insert(0, "12")
        widget(panel, 4, 1).insert(0, "少翻了一组连拍")
        assert isinstance(widget(panel, 5, 1), ttk.Combobox)
        widget(panel, 5, 1).set("愿意")
        widget(panel, 8, 1).invoke()
        with closing(sqlite3.connect(app.db_path)) as db:
            row = db.execute("SELECT finished-started,browsed,saved_steps,reuse,subject,feedback_pending FROM subject_trials").fetchone()
        assert row == (35, 12, "少翻了一组连拍", "愿意", "沿江跑步", 0)
        notes = str(widget(panel, 10, 0).cget("text"))
        assert all(value in notes for value in ("少翻了一组连拍", "愿意", "沿江跑步"))
        widget(panel, 8, 0).invoke()
        widget(panel, 8, 2).invoke()
        widget(panel, 8, 1).invoke()
        with closing(sqlite3.connect(app.db_path)) as db:
            assert db.execute("SELECT outcome FROM subject_trials ORDER BY id").fetchall() == [("ready",), ("no_selection",)]
    finally:
        root.destroy()
