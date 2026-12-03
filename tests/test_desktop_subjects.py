"""Exercise desktop classification through its folder entry point with small local photos."""
import sqlite3
from contextlib import closing
from threading import Event

import pytest

from src import desktop_subjects as desktop
from src.database import PhotoDatabase
from tests.exif_maker import TAG_DATETIME_ORIGINAL, TAG_MODEL, ascii_value, build_tiff

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")


def write_jpeg(path, color="red", **options):
    with Image.new("RGB", (32, 24), color) as image:
        image.save(path, **options)


@pytest.fixture
def shoot(tmp_path, monkeypatch):
    folder = tmp_path / "shoot"
    folder.mkdir()
    for index in range(14):
        write_jpeg(folder / f"{index:02}.jpg", "red" if index % 2 else "blue")
    models = tmp_path / "models"
    for name in (*desktop.CLIP_MODEL_PATHS, desktop.REGION_MODEL):
        asset = models / name
        asset.parent.mkdir(parents=True, exist_ok=True)
        asset.write_bytes(b"initial model")

    class Encoder:
        def __init__(self, path):
            self.text = np.zeros((len(desktop.ALL_CAPTIONS), 2), dtype=np.float32)
            self.text[:2] = [[0.4, 0], [0, 0.4]]

        def image_vectors(self, image):
            red, _, blue = image.getpixel((0, 0))
            vector = [1, 0] if red > blue else [0, 1]
            return np.array([vector, vector], dtype=np.float32)

    class Segmenter:
        def __init__(self, path):
            pass

        def segment(self, image):
            return np.zeros((8, 8), dtype=np.uint8)

    monkeypatch.setattr(desktop, "OverviewEncoder", Encoder)
    monkeypatch.setattr(desktop, "SkyAnalyzer", Segmenter)
    monkeypatch.setattr(desktop, "import_module", lambda name: None)
    return tmp_path / "catalog.db", folder, models


def test_cold_progress_warm_open_and_pick_list(shoot, monkeypatch):
    db_path, folder, models = shoot
    updates = []
    cold = desktop.run_overview(db_path, folder, models=models, on_update=updates.append)
    assert (cold.stage, cold.done, cold.total, cold.failed, cold.reused) == ("done", 14, 14, 0, 0)
    assert any(s.groups and 0 < s.done < s.total for s in updates)
    assert {i for g in cold.groups for i in g.members} == set(range(14))
    assert all(set(g.representatives) <= set(g.members) for g in cold.groups)
    path = folder / "01.jpg"
    with PhotoDatabase.open(db_path) as db:
        pick = db.create_pick_list("交付")
        db.change_pick_list(pick, [path], add=True)

    def unexpected(*args):
        pytest.fail("An unchanged shoot should reopen without running the model")

    monkeypatch.setattr(desktop, "OverviewEncoder", unexpected)
    monkeypatch.setattr(desktop, "SkyAnalyzer", unexpected)
    warm = desktop.run_overview(db_path, folder, models=models)
    assert warm.reused == warm.total == 14
    assert (warm.captures, warm.groups, warm.near_pairs) == (cold.captures, cold.groups, cold.near_pairs)
    with PhotoDatabase.open(db_path) as db:
        assert db.pick_list_paths(pick) == {str(path)}


def test_cancel_disconnect_and_resume(shoot):
    db_path, folder, models = shoot
    stop = Event()

    def stop_after_first_groups(snapshot):
        if snapshot.groups:
            stop.set()

    partial = desktop.run_overview(db_path, folder, models=models, on_update=stop_after_first_groups,
                                   cancelled=stop.is_set)
    assert partial.stage == "cancelled" and 4 <= partial.done < partial.total and partial.failed == 0
    with closing(sqlite3.connect(db_path)) as conn:
        assert conn.execute("SELECT COUNT(*) FROM subject_image_features").fetchone() == (partial.done,)
    offline = folder.with_name("disconnected")

    def disconnect_after_scan(snapshot):
        if snapshot.stage == "models":
            folder.rename(offline)

    missing = desktop.run_overview(db_path, folder, models=models, on_update=disconnect_after_scan)
    assert missing.stage == "cancelled" and missing.done < missing.total
    assert any("断开" in issue for issue in missing.issues)
    with pytest.raises(FileNotFoundError):
        desktop.run_overview(db_path, folder, models=models)
    offline.rename(folder)
    resumed = desktop.run_overview(db_path, folder, models=models)
    assert (resumed.stage, resumed.reused, resumed.done, resumed.failed) == ("done", partial.done, 14, 0)
    assert {i for g in resumed.groups for i in g.members} == set(range(14))


def test_scan_cancel_registers_accessible_folder_and_preserves_progress(shoot):
    db_path, folder, models = shoot
    stop = Event()

    def cancel_during_scan(snapshot):
        if snapshot.stage == "scan" and snapshot.done:
            stop.set()

    partial = desktop.run_overview(db_path, folder, models=models, on_update=cancel_during_scan,
                                   cancelled=stop.is_set)
    assert partial.stage == "scan_cancelled" and 0 < partial.done < partial.total == 14
    with PhotoDatabase.open(db_path) as db:
        [entry] = db.list_folders()
        assert entry.path == folder and entry.last_scanned_at is None
        assert entry.photo_count == partial.done
    with pytest.raises(FileNotFoundError):
        desktop.run_overview(db_path, folder.with_name("missing"), models=models)
    completed = desktop.run_overview(db_path, folder, models=models)
    assert completed.stage == "done" and completed.total == 14
    with PhotoDatabase.open(db_path) as db:
        [entry] = db.list_folders()
        assert entry.path == folder and entry.last_scanned_at and entry.photo_count == 14


@pytest.mark.parametrize("missing", ["PIL.ImageTk", "numpy", "onnxruntime", "tokenizers"])
def test_missing_runtime_explained_before_publishing_cached_cards(shoot, monkeypatch, missing):
    db_path, folder, models = shoot
    warm = desktop.run_overview(db_path, folder, models=models)
    assert warm.groups

    def import_partial(name):
        if name == missing:
            raise ImportError(name)

    monkeypatch.setattr(desktop, "import_module", import_partial)
    updates = []
    with pytest.raises(RuntimeError, match="requirements-ai.txt"):
        desktop.run_overview(db_path, folder, models=models, on_update=updates.append)
    assert not any(s.groups for s in updates)


def test_damaged_cache_reextracts_only_affected_capture(shoot):
    db_path, folder, models = shoot
    cold = desktop.run_overview(db_path, folder, models=models)
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute("UPDATE subject_image_features SET thumbnail=? WHERE path=?", (b"damaged", str(folder / "01.jpg")))
        conn.execute("UPDATE subject_text_embeddings SET vectors=zeroblob(length(vectors))")
    recovered = desktop.run_overview(db_path, folder, models=models)
    assert (recovered.done, recovered.reused, recovered.failed) == (14, 13, 0)
    assert (recovered.captures, recovered.groups) == (cold.captures, cold.groups)
    assert desktop.run_overview(db_path, folder, models=models).reused == 14


def test_bad_photo_reports_failure_and_retries_after_repair(shoot):
    db_path, folder, models = shoot
    photo = folder / "01.jpg"
    photo.write_bytes(b"damaged jpg")
    first = desktop.run_overview(db_path, folder, models=models)
    assert first.failed == 1 and first.done == 14
    errors = next(g for g in first.groups if g.kind == "error")
    assert [first.captures[i].files[0].path for i in errors.members] == [photo]
    write_jpeg(photo)
    repaired = desktop.run_overview(db_path, folder, models=models)
    assert (repaired.failed, repaired.reused) == (0, 13)
    assert all(g.kind != "error" for g in repaired.groups)


def test_pair_and_model_changes_invalidate_relevant_features(shoot):
    db_path, folder, models = shoot
    metadata = build_tiff([(TAG_MODEL, *ascii_value("Test Camera"))],
                          [(TAG_DATETIME_ORIGINAL, *ascii_value("2026:01:02 12:00:00"))])
    write_jpeg(folder / "00.jpg", exif=b"Exif\x00\x00" + metadata)
    raw = folder / "00.NEF"
    raw.write_bytes(metadata)
    cold = desktop.run_overview(db_path, folder, models=models)
    pair = next(c for c in cold.captures if len(c.files) == 2)
    assert pair.preview.path == folder / "00.jpg"
    assert cold.total == 14 and sum(len(c.files) for c in cold.captures) == 15
    raw.write_bytes(metadata + b"\x00")
    assert desktop.run_overview(db_path, folder, models=models).reused == 13
    text_asset = models / desktop.CLIP_MODEL_PATHS[1]
    text_asset.write_bytes(b"replacement text model")
    assert desktop.run_overview(db_path, folder, models=models).reused == 14
    (models / desktop.REGION_MODEL).write_bytes(b"replacement segmentation model")
    assert desktop.run_overview(db_path, folder, models=models).reused == 0
