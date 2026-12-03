"""Progressive, resumable subject overviews for a folder in the desktop catalog."""
from __future__ import annotations

import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from functools import lru_cache
from hashlib import file_digest, sha256
from importlib import import_module
from io import BytesIO
from itertools import chain
from os import scandir
from os.path import normcase
from pathlib import Path
from time import monotonic

from src.clip_encoder import CLIP_MODEL_PATHS
from src.database import PhotoDatabase
from src.photo_info import PhotoInfo
from src.preview import PreviewError, ensure_pillow, is_supported, load_color_preview
from src.scan_catalog import scan_catalog
from src.sky_ai import MODEL_FILE as REGION_MODEL, SkyAnalyzer
from src.subject_overview import ALL_CAPTIONS, OverviewEncoder, Thresholds
from src.subject_regions import Region, crop_subject, locate_subject, regional_topics
from src.subject_validation import (
    _near_pairs, _overview, capture_files, reconcile_burst_topics, stabilize_views,
)
from src.subject_vocabulary import VERSION
from src.work_queue import bounded_results


@dataclass(frozen=True)
class Capture:
    files: tuple[PhotoInfo, ...]
    thumbnail: bytes | None = None
    preview: PhotoInfo | None = None
    error: str | None = None


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    kind: str
    members: tuple[int, ...]
    representatives: tuple[int, ...]


@dataclass(frozen=True)
class OverviewSnapshot:
    folder: Path
    stage: str
    done: int = 0
    total: int = 0
    reused: int = 0
    failed: int = 0
    issues: tuple[str, ...] = ()
    captures: tuple[Capture, ...] = ()
    groups: tuple[Group, ...] = ()
    near_pairs: tuple[tuple[int, int], ...] = ()


# Bump the extractor revision for changes to preview pixels, region selection,
# or crop geometry. Text-scoring changes only require a new analysis revision.
EXTRACTOR_VERSION = "clip-full-center-canopy-foreground-v3"
ANALYSIS_VERSION = "subject-regions-2"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS subject_image_features (
    path TEXT PRIMARY KEY, companion TEXT, stamp TEXT NOT NULL, extractor TEXT NOT NULL,
    vectors BLOB NOT NULL, region TEXT, preview_no INTEGER NOT NULL, thumbnail BLOB NOT NULL
);
CREATE INDEX IF NOT EXISTS subject_companion ON subject_image_features(companion);
CREATE TRIGGER IF NOT EXISTS remove_subject_features AFTER DELETE ON photos BEGIN
    DELETE FROM subject_image_features WHERE path = OLD.path OR companion = OLD.path;
END;
CREATE TABLE IF NOT EXISTS subject_folder_analysis (
    folder TEXT PRIMARY KEY, version TEXT NOT NULL, total INTEGER NOT NULL, failed INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS subject_text_embeddings (
    version TEXT PRIMARY KEY, dimensions INTEGER NOT NULL, vectors BLOB NOT NULL,
    digest TEXT NOT NULL
);
"""


@lru_cache(maxsize=16)
def _asset_digest(path, size, mtime_ns, ctime_ns):
    with path.open("rb") as handle:
        return file_digest(handle, "sha256").hexdigest()


def check_runtime():
    """Check the local software required for desktop inference and displaying its previews."""
    # Cached thumbnails still need Pillow's Tk bridge; check before publishing any cards.
    for label, module in (("Pillow", "PIL.ImageTk"), ("NumPy", "numpy"),
                          ("ONNX Runtime", "onnxruntime"), ("Tokenizers", "tokenizers")):
        try:
            if label == "Pillow":
                ensure_pillow()
            import_module(module)
        except (ImportError, OSError, RuntimeError) as exc:
            raise RuntimeError(
                f"题材分析缺少或无法加载 {label}。源码安装请在项目目录运行 "
                "python -m pip install -r requirements-ai.txt，然后重新打开软件。"
            ) from exc


def _versions(models, thresholds):
    assets = []
    for name in (*CLIP_MODEL_PATHS, REGION_MODEL):
        path = models / name
        stat = path.stat()
        assets.append(_asset_digest(path, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))
    vision, text, tokenizer, segmenter = assets
    feature_version = sha256(f"{EXTRACTOR_VERSION}/{vision}/{segmenter}".encode()).hexdigest()
    caption_spec = [text, tokenizer, [topic.prompts for topic in ALL_CAPTIONS]]
    text_version = sha256(json.dumps(caption_spec).encode()).hexdigest()
    rules = [ANALYSIS_VERSION, VERSION, feature_version, text_version, asdict(thresholds)]
    return feature_version, text_version, sha256(json.dumps(rules, sort_keys=True).encode()).hexdigest()


def _text_embeddings(conn, version, load_encoder):
    import numpy as np

    cached = conn.execute("SELECT dimensions, vectors, digest FROM subject_text_embeddings WHERE version=?",
                          (version,)).fetchone()
    if cached:
        width, data, digest = cached
        if (isinstance(width, int) and width > 0 and isinstance(data, bytes)
                and len(data) == len(ALL_CAPTIONS) * width * 4 and sha256(data).hexdigest() == digest):
            return np.frombuffer(data, dtype="<f4").reshape(len(ALL_CAPTIONS), width)
    text = load_encoder().text
    data = text.astype("<f4", copy=False).tobytes()
    with conn:
        conn.execute("INSERT OR REPLACE INTO subject_text_embeddings VALUES(?,?,?,?)",
                     (version, text.shape[1], data, sha256(data).hexdigest()))
    return text


def _stamp(files):
    return json.dumps([(normcase(str(f.path)), f.size_bytes, f.file_mtime_ns) for f in files])


def _check_files(files):
    for info in files:
        stat = info.path.stat()
        if (stat.st_size, stat.st_mtime_ns) != (info.size_bytes, info.file_mtime_ns):
            raise PreviewError(f"原片已变更，请重试：{info.file_name}")


@dataclass
class _Feature:
    views: object
    region: Region | None
    local: object
    preview_no: int
    thumbnail: bytes


def _feature_digest(vectors, region_json, preview_no, thumbnail):
    digest = sha256(vectors)
    digest.update(json.dumps([region_json, preview_no]).encode())
    digest.update(thumbnail)
    return digest.digest()


def _extract(files, encoder, segmenter):
    errors = []
    for number, info in enumerate(files):
        try:
            image = load_color_preview(info)
        except (OSError, PreviewError, ValueError, SyntaxError) as exc:
            errors.append(f"{info.file_name} · {exc}")
            continue
        with image:
            views = encoder.image_vectors(image)
            region = locate_subject(segmenter.segment(image), image)
            local = None
            if region and region.family != "water":
                with crop_subject(image, region) as crop:
                    local = encoder.clip.image_vector(crop)
            image.thumbnail((320, 240))
            with BytesIO() as stream:
                image.save(stream, format="JPEG", quality=80)
                return _Feature(views, region, local, number, stream.getvalue())
    raise PreviewError(" / ".join(errors))


def _load_feature(conn, files, version, width):
    import numpy as np

    row = conn.execute(
        "SELECT vectors, region, preview_no, thumbnail FROM subject_image_features "
        "WHERE path=? AND extractor=? AND stamp=?", (str(files[0].path), version, _stamp(files)),
    ).fetchone()
    if row is None:
        return None
    try:
        payload, region_json, preview_no, thumb = row
        digest, vectors = payload[:32], payload[32:]
        if digest != _feature_digest(vectors, region_json, preview_no, thumb):
            return None
        region = Region(**json.loads(region_json)) if region_json else None
        has_crop = region is not None and region.family != "water"
        array = np.frombuffer(vectors, dtype="<f4").reshape(2 + int(has_crop), width)
        if not 0 <= preview_no < len(files) or not thumb or not np.isfinite(array).all():
            return None
        return _Feature(array[:2], region, array[2] if has_crop else None, preview_no, thumb)
    except (ValueError, TypeError, KeyError):
        return None


def _save_feature(conn, files, version, feature):
    import numpy as np

    vectors = feature.views if feature.local is None else np.vstack((feature.views, feature.local))
    raw_vectors = vectors.astype("<f4", copy=False).tobytes()
    region_json = json.dumps(asdict(feature.region)) if feature.region else None
    digest = _feature_digest(raw_vectors, region_json, feature.preview_no, feature.thumbnail)
    companion = str(files[1].path) if len(files) > 1 else None
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        for f in files:
            current = conn.execute("SELECT size_bytes, file_mtime_ns FROM photos WHERE path=?", (str(f.path),)).fetchone()
            if current != (f.size_bytes, f.file_mtime_ns):
                raise PreviewError(f"图库记录已变化，请重试：{f.file_name}")
        conn.execute(
            "INSERT OR REPLACE INTO subject_image_features "
            "(path, companion, stamp, extractor, vectors, region, preview_no, thumbnail) VALUES (?,?,?,?,?,?,?,?)",
            (str(files[0].path), companion, _stamp(files), version, digest + raw_vectors,
             region_json, feature.preview_no, feature.thumbnail),
        )


def _group_captures(captures, features, text, thresholds):
    """Map the offline classifier's dense vector indices to stable capture indices."""
    import numpy as np

    groups = []
    indices = sorted(features)
    near = []
    if indices:
        frame_vectors = np.stack([features[i].views for i in indices])
        vectors = frame_vectors[:, 0, :]
        near = _near_pairs(indices, [c.files for c in captures], vectors)
        row_of = {i: row for row, i in enumerate(indices)}
        pairs = [(row_of[a], row_of[b]) for a, b in near]
        views = stabilize_views(frame_vectors @ text.T, frame_vectors, pairs)
        names = []
        for row, index in enumerate(indices):
            feature = features[index]
            local = feature.local @ text.T if feature.local is not None else None
            names.append(regional_topics(views[row], feature.region, local, thresholds))
        names = reconcile_burst_topics(names, frame_vectors, pairs)
        _, groups_data, _ = _overview(names, vectors, views, thresholds)
        for group in groups_data:
            members = tuple(indices[row] for row in group["members"])
            key = group["id"]
            if group["kind"] == "similar":
                # Display ranks can change between runs. Keep the group anchored to a capture.
                anchor = normcase(str(captures[members[0]].files[0].path))
                key = "similar-" + sha256(anchor.encode("utf-8")).hexdigest()
            covers = tuple(indices[row] for row in group["representatives"])
            groups.append(Group(key, group["name_zh"], group["kind"], members, covers))
    errors = tuple(i for i, capture in enumerate(captures) if capture.error)
    if errors:
        groups.append(Group("errors", "分析失败", "error", errors, ()))
    return tuple(groups), tuple(map(tuple, near))


def run_overview(db_path, folder, *, on_update=lambda snapshot: None, cancelled=lambda: False, models=None):
    """Scan a source folder, persist each completed embedding and publish immutable snapshots."""
    folder = Path(folder).expanduser().resolve()
    state = OverviewSnapshot(folder, "scan")
    on_update(state)
    last_update = 0.

    def scan_progress(done, total, name):
        nonlocal state, last_update
        now = monotonic()
        if now - last_update >= .25 or done == total:
            state = replace(state, done=done, total=total)
            on_update(state)
            last_update = now

    with PhotoDatabase.open(db_path) as db:
        try:
            # Opening the directory checks permission as well as existence before registration.
            with scandir(folder):
                pass
        except (FileNotFoundError, NotADirectoryError) as exc:
            raise FileNotFoundError(f"素材文件夹无法访问，重新连接后可以继续：{folder}") from exc
        except OSError as exc:
            raise OSError(f"无法读取素材文件夹：{folder} · {exc}") from exc
        db.add_folder(folder)
        scan, infos, _ = scan_catalog(db, folder, progress=scan_progress, cancelled=cancelled)
        if cancelled():
            # The enumerator may have stopped before discovering every file.
            total = scan.total_files if infos else state.total
            state = replace(state, stage="scan_cancelled", done=len(infos), total=total)
            on_update(state)
            return state
        if not folder.is_dir():
            raise FileNotFoundError(f"素材文件夹无法访问，重新连接后可以继续：{folder}")
        issues = tuple(f"{issue.path} · {issue.message}" for issue in scan.issues)
        db.mark_folder_scanned(folder)
        files = capture_files(info for info in infos if is_supported(info.category))
    captures = [Capture(tuple(items)) for items in files]
    state = OverviewSnapshot(folder, "models" if captures else "done", total=len(files), issues=issues,
                             captures=tuple(captures))
    on_update(state)
    if not captures:
        return state
    if cancelled():
        state = replace(state, stage="cancelled")
        on_update(state)
        return state
    check_runtime()
    if models is None:
        from src.subject_models import find_models
        models = find_models()
    else:
        models = Path(models)
    thresholds = Thresholds()
    extractor, text_version, version = _versions(models, thresholds)
    encoder = segmenter = None

    def load_encoder():
        nonlocal encoder
        if encoder is None:
            encoder = OverviewEncoder(models)
        return encoder

    def load_extractor():
        nonlocal segmenter
        if segmenter is None:
            segmenter = SkyAnalyzer(models / REGION_MODEL)
        return load_encoder(), segmenter

    with closing(sqlite3.connect(db_path, timeout=15)) as conn:
        conn.executescript(_SCHEMA)
        text = _text_embeddings(conn, text_version, load_encoder)
        return _analyze_folder(conn, state, captures, text, load_extractor, thresholds, extractor, version,
                               on_update, cancelled)


def _analyze_folder(conn, state, captures, text, load_extractor, thresholds, extractor, version, on_update, cancelled):
    features = {}
    done = reused = failed = last_grouped = 0
    disconnected = False
    last_update = last_overview = monotonic()

    def publish(stage="analysis", *, force=False):
        nonlocal state, last_grouped, last_update, last_overview
        now = monotonic()
        # Refresh the first useful groups immediately. Regroup large sets less frequently.
        refresh = (done >= 4 and not last_grouped) or (
            now - last_overview >= 3 and done - last_grouped >= max(10, min(128, last_grouped // 4))
        )
        if force or refresh:
            groups, near = _group_captures(captures, features, text, thresholds)
            state = replace(state, captures=tuple(captures), groups=groups, near_pairs=near)
            last_grouped, last_overview = done, now
        if force or refresh or now - last_update >= .25:
            state = replace(state, stage=stage, done=done, reused=reused, failed=failed)
            on_update(state)
            last_update = now

    def accept(i, feature):
        features[i] = feature
        capture = captures[i]
        captures[i] = replace(capture, preview=capture.files[feature.preview_no], thumbnail=feature.thumbnail)

    def record_error(i, exc):
        nonlocal failed, disconnected
        failed += 1
        captures[i] = replace(captures[i], error=str(exc))
        if not state.folder.is_dir():
            disconnected = True

    def pending():
        nonlocal done, reused
        # Spread the initial cards across the shoot even when it starts with a long burst.
        step = max(1, len(captures) // 12)
        first = tuple(range(0, len(captures), step))[:12]
        for i in chain(first, (j for j in range(len(captures)) if j not in first)):
            if cancelled() or disconnected:
                break
            files = captures[i].files
            try:
                _check_files(files)
                feature = _load_feature(conn, files, extractor, text.shape[1])
            except (OSError, PreviewError) as exc:
                record_error(i, exc)
            else:
                if feature is None:
                    # Model initialization happens on this thread before submitting work.
                    # A missing runtime is a folder-level issue, rather than one error per photo.
                    load_extractor()
                    yield i
                    continue
                accept(i, feature)
                reused += 1
            done += 1
            publish()

    def extract(i):
        return _extract(captures[i].files, *load_extractor())

    with ThreadPoolExecutor(max_workers=2) as pool:
        for i, future in bounded_results(pool, pending(), extract, limit=2, cancelled=lambda: cancelled() or disconnected):
            try:
                feature = future.result()
                _check_files(captures[i].files)
                _save_feature(conn, captures[i].files, extractor, feature)
                accept(i, feature)
            except sqlite3.Error:
                raise
            except Exception as exc:
                record_error(i, exc)
            done += 1
            publish()

    if disconnected or not state.folder.is_dir():
        state = replace(state, issues=(*state.issues, "素材文件夹已断开，重新连接后可继续。"))
        disconnected = True
    stage = "cancelled" if cancelled() or disconnected else "done"
    if stage == "done":
        with conn:
            conn.execute("INSERT OR REPLACE INTO subject_folder_analysis(folder,version,total,failed) VALUES(?,?,?,?)",
                         (str(state.folder), version, state.total, failed))
    publish(stage, force=True)
    return state
