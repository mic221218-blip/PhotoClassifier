"""Run the offline subject overview on authorized, session-level splits."""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from datetime import datetime
from hashlib import file_digest, sha256
from html import escape
from io import BytesIO
import json
from pathlib import Path
from random import Random
from time import perf_counter

from src.ai_analysis import analyze_batch
from src.clip_encoder import CLIP_MODEL_PATHS
from src.exif_reader import read_photo_info
from src.paths import model_directories
from src.preview import PreviewError, is_supported, load_color_preview
from src.scanner import scan_folder
from src.sky_ai import MODEL_FILE as REGION_MODEL, SkyAnalyzer
from src.subject_regions import crop_subject, locate_subject, regional_topics
from src.subject_overview import (
    ALL_CAPTIONS, BROAD_KEYS, FAMILY_OF, FINE_KEYS, OverviewEncoder, Thresholds, choose_covers,
    similarity_groups,
)
from src.subject_vocabulary import FAMILIES, VERSION

ROOT = Path(__file__).resolve().parents[1]
SPLITS = ("development", "validation", "regression", "blind")
FORMAT_FOLDERS = {"raw", "nef", "jpg", "jpeg", "jepg"}
KEYS = (*FINE_KEYS, *BROAD_KEYS, "unclear")
LABELS = dict(zip(KEYS, ALL_CAPTIONS, strict=True))


def model_folder(explicit):
    for folder in (explicit,) if explicit else model_directories(ROOT):
        if all((folder / asset).is_file() for asset in CLIP_MODEL_PATHS):
            return folder
    raise ValueError("未找到完整的 CLIP int8 模型与 tokenizer，请检查 --models 或本地模型目录。")


def fingerprint(models, thresholds):
    def sha(path):
        with path.open("rb") as handle:
            return file_digest(handle, "sha256").hexdigest()

    sources = (
        "subject_vocabulary.py", "subject_overview.py", "subject_validation.py",
        "clip_encoder.py", "preview.py", "scanner.py", "exif_reader.py", "ai_analysis.py",
        "subject_regions.py", "sky_ai.py",
    )
    weights = list(CLIP_MODEL_PATHS)
    if (models / REGION_MODEL).is_file():
        weights.append(REGION_MODEL)
    return {
        "vocabulary": VERSION,
        "thresholds": asdict(thresholds),
        "model_sha256": {path.as_posix(): sha(models / path) for path in weights},
        "source_sha256": {name: sha(ROOT / "src" / name) for name in sources},
    }


def _json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_sessions(manifest):
    """Keep a whole session in one split, even when it spans several source roots."""
    sessions = json.loads(manifest.read_text(encoding="utf-8-sig"))["sessions"]
    seen_ids = set()
    seen_roots = []
    for session in sessions:
        name = session["id"]
        if not name or any(char not in "abcdefghijklmnopqrstuvwxyz0123456789-_" for char in name):
            raise ValueError(f"场次 ID 只可使用小写英文字母、数字、连字符或下划线：{name}")
        if name in seen_ids or session["split"] not in SPLITS or not session["approval"].strip():
            raise ValueError(f"场次 ID、分区或素材授权记录无效：{name}")
        seen_ids.add(name)
        session["roots"] = [(manifest.parent / Path(path)).resolve() for path in session["roots"]]
        if not session["roots"]:
            raise ValueError(f"场次缺少素材目录：{name}")
        for root in session["roots"]:
            for other in seen_roots:
                if root.is_relative_to(other) or other.is_relative_to(root):
                    raise ValueError(f"素材目录存在重叠：{root} 与 {other}")
            seen_roots.append(root)
    return sessions


def capture_files(infos):
    buckets = defaultdict(list)
    for info in infos:
        parent = info.path.parent
        if parent.name.casefold() in FORMAT_FOLDERS:
            parent = parent.parent
        buckets[parent, info.path.stem.casefold()].append(info)

    captures = []
    for files in buckets.values():
        if len(files) == 2 and {item.category for item in files} == {"nef", "jpeg"}:
            jpeg, raw = sorted(files, key=lambda item: item.category)
            comparable = jpeg.taken_at and jpeg.camera and raw.taken_at and raw.camera
            if comparable and (jpeg.taken_at, jpeg.camera.casefold()) == (raw.taken_at, raw.camera.casefold()):
                captures.append((jpeg, raw))
                continue
        captures.extend((info,) for info in files)
    return sorted(captures, key=lambda items: (items[0].taken_at or "9999", items[0].path))


class CaptureAnalyzer:
    def __init__(self, encoder, pairs, segmenter):
        self.encoder = encoder
        self.pairs = pairs
        self.segmenter = segmenter

    def analyze(self, info):
        errors = []
        for preview in self.pairs[info.path]:
            try:
                image = load_color_preview(preview)
            except (OSError, PreviewError, ValueError, SyntaxError) as exc:
                errors.append(str(exc))
                continue
            with image:
                vectors = self.encoder.image_vectors(image)
                region = locate_subject(self.segmenter.segment(image), image) if self.segmenter else None
                local_scores = None
                if region and region.family != "water":
                    with crop_subject(image, region) as crop:
                        local_scores = self.encoder.clip.image_vector(crop) @ self.encoder.text.T
                image.thumbnail((320, 240))
                with BytesIO() as buffer:
                    image.save(buffer, format="JPEG", quality=80)
                    return vectors, buffer.getvalue(), preview.path, region, local_scores
        raise PreviewError(" / ".join(errors))


def _overview(names, vectors, views, thresholds):
    unknown = [i for i, labels in enumerate(names) if not labels]
    grouped = defaultdict(list)
    for index, labels in enumerate(names):
        for label in labels:
            grouped[label].append(index)
    groups = []

    def add_group(key, zh, en, kind, members, strength=None, covers=True):
        representatives = choose_covers(
            vectors, members, thresholds.cover_max_similarity, strength=strength,
        ) if covers else []
        groups.append({"id": key, "name_zh": zh, "name_en": en, "kind": kind, "members": members,
                       "count": len(members), "representatives": representatives})

    for key, members in sorted(grouped.items(), key=lambda item: (-len(item[1]), item[0])):
        column = KEYS.index(key)
        add_group(key, LABELS[key].zh, LABELS[key].en, "broad" if key in FAMILIES else "fine",
                  members, views[members, :, column].mean(axis=1))
    similar = similarity_groups(vectors, unknown, thresholds.similar_min)
    for number, members in enumerate(sorted(similar, key=len, reverse=True), 1):
        add_group(f"similar-{number}", f"相似画面 {number}", f"Similar scenes {number}", "similar", members)
    clustered = {i for members in similar for i in members}
    pending = [i for i in unknown if i not in clustered]
    if pending:
        add_group("pending", "待确认", "To review", "pending", pending)
    coverage = Counter("fine" if labels[0] in FINE_KEYS else "broad" for labels in names if labels)
    coverage.update(similar=len(clustered), pending=len(pending), dual=sum(len(labels) == 2 for labels in names))
    return names, groups, dict(coverage)


def _near_pairs(indices, captures, vectors):
    """Flag nearby comparisons for review. Keep every frame in the output."""
    previous = {}
    pairs = []
    for row, index in enumerate(indices):
        info = captures[index][0]
        if not (info.taken_at and info.camera):
            continue
        timestamp = datetime.fromisoformat(info.taken_at)
        if info.camera in previous:
            earlier, other_row, other_index = previous[info.camera]
            if (timestamp - earlier).total_seconds() <= 5 and vectors[row] @ vectors[other_row] >= 0.970:
                pairs.append([other_index, index])
        previous[info.camera] = timestamp, row, index
    return pairs


def _review(groups, rows, near_pairs):
    rng = Random(34081)
    sample = defaultdict(list)

    def include(indices, reason):
        for index in indices:
            sample[index].append(reason)

    named = [group for group in groups if group["kind"] in ("fine", "broad")]
    dual = [i for i, row in enumerate(rows) if len(row["topics"]) == 2]
    include(rng.sample(dual, min(6, len(dual))), "dual")
    for group in sorted(named, key=lambda item: item["count"]):
        if len(sample) >= 30:
            break
        if not any(index in sample for index in group["members"]):
            include([rng.choice(group["members"])], "named_group")
    remaining = [i for i, row in enumerate(rows) if row["topics"] and i not in sample]
    include(rng.sample(remaining, min(30 - len(sample), len(remaining))), "named_random")
    similar = [g for g in groups if g["kind"] == "similar"]
    others = similar[2:]
    for group in similar[:2] + rng.sample(others, min(2, len(others))):
        members = group["members"]
        include(rng.sample(members, min(3, len(members))), group["id"])
    pending = next((g["members"] for g in groups if g["kind"] == "pending"), [])
    include(rng.sample(pending, min(8, len(pending))), "pending")
    for pair in rng.sample(near_pairs, min(4, len(near_pairs))):
        include(pair, "near_pair")
    return [{"capture": index, "strata": reasons} for index, reasons in sorted(sample.items())]


def _write_pages(folder, groups, rows, review):
    style = """<meta charset="utf-8"><style>
body{font:16px system-ui;margin:2rem;background:#14181c;color:#eee}
details{margin:1rem 0}summary{cursor:pointer;padding:.5rem}
figure{display:inline-grid;vertical-align:top;width:165px;margin:.35rem}
img{width:165px;height:112px;object-fit:contain;background:#20262c}
a{color:#9bd4ff}
</style>"""

    def card(index, *, blind=False):
        row = rows[index]
        suffix = "" if blind else " · " + escape(Path(row["files"][0]["path"]).name)
        thumb = f'<img loading="lazy" src="{row["thumbnail"]}" alt="">' if row["thumbnail"] else ""
        return f"<figure>{thumb}<figcaption>#{index + 1}{suffix}</figcaption></figure>"

    overview = [style, "<title>自动题材总览</title><h1>自动题材总览</h1>"]
    for group in groups:
        name = escape(group["name_zh"])
        overview.append(f"<section><h2>{name} · {group['count']} 张</h2>")
        overview.extend(card(i) for i in group["representatives"])
        overview.append("<details><summary>展开照片</summary>")
        overview.extend(card(i) for i in group["members"])
        overview.append("</details></section>")
    (folder / "overview.html").write_text("\n".join(overview), encoding="utf-8")
    refs = [style, "<title>抽查样片</title><h1>抽查样片</h1>"]
    refs.extend(card(item["capture"], blind=True) for item in review)
    (folder / "review.html").write_text("\n".join(refs), encoding="utf-8")


def stabilize_views(views, frame_vectors, pairs):
    """Average only direct temporal neighbours that agree in both global views."""
    pooled = 2 * views
    weights = [2] * len(views)
    for left, right in pairs:
        similarities = (frame_vectors[left] * frame_vectors[right]).sum(axis=1)
        if similarities.min() >= 0.985:
            pooled[left] += views[right]
            pooled[right] += views[left]
            weights[left] += 1
            weights[right] += 1
    for i, weight in enumerate(weights):
        pooled[i] /= weight
    return pooled


def reconcile_burst_topics(names, frame_vectors, pairs):
    """Align supported names across short, visually consistent capture sequences."""
    bursts = []
    burst_by_frame = {}
    for left, right in pairs:
        burst = burst_by_frame.get(left)
        candidates = burst if burst is not None else [left]
        # Check all members so gradually changing compositions cannot join
        # frames across a chain of similar neighbours.
        similarity = (frame_vectors[candidates] * frame_vectors[right]).sum(axis=2)
        if len(candidates) >= 12 or similarity.min() < 0.978:
            continue
        if burst is None:
            bursts.append(candidates)
            burst_by_frame[left] = candidates
        candidates.append(right)
        burst_by_frame[right] = candidates

    reconciled = list(names)
    for burst in bursts:
        labels = [names[row] for row in burst]
        if not all(labels) or len(set(labels)) == 1:
            continue
        primary = Counter(item[0] for item in labels)
        families = {FAMILY_OF.get(key, key) for key in primary}
        if len(families) != 1:
            continue
        leading, votes = primary.most_common(1)[0]
        common_primary = leading if 3 * votes >= 2 * len(burst) else next(iter(families))
        second = labels[0][1:]
        common_secondary = second if all(item[1:] == second for item in labels) else ()
        for row in burst:
            reconciled[row] = (common_primary, *common_secondary)
    return reconciled


def run_session(session, output, encoder, thresholds, spec, model_seconds, segmenter):
    start = perf_counter()
    scans = [scan_folder(root) for root in session["roots"]]
    file_counts = Counter(item.category for scan in scans for item in scan.files)
    scans_seconds = perf_counter() - start
    infos = [read_photo_info(item.path, item.category)
             for scan in scans for item in scan.files if is_supported(item.category)]
    captures = capture_files(infos)
    paired_seconds = perf_counter() - start - scans_seconds
    if not captures:
        raise ValueError(f"{session['id']} 没有可分析的照片。")

    output.mkdir()
    (output / "thumbs").mkdir()
    pairs = {items[0].path: items for items in captures}
    ids = {items[0].path: index for index, items in enumerate(captures)}
    features, errors = {}, {}

    def save(info, mtime, result):
        vectors, thumbnail, preview_path, region, local_scores = result
        index = ids[info.path]
        (output / "thumbs" / f"{index + 1}.jpg").write_bytes(thumbnail)
        features[index] = vectors, preview_path, region, local_scores
        return True

    analyze_batch(
        [items[0] for items in captures], make_analyzer=lambda: CaptureAnalyzer(encoder, pairs, segmenter),
        has_result=lambda info, mtime: False, save_result=save, progress=lambda *args: None,
        cancelled=lambda: False, workers=2,
        on_error=lambda info, error: errors.update({ids[info.path]: error}),
    )
    encoded_at = perf_counter()
    np = encoder.np
    indices = sorted(features)
    frame_vectors = np.stack([features[index][0] for index in indices]) if indices else np.empty(
        (0, 2, encoder.text.shape[1]), dtype=np.float32,
    )
    views = frame_vectors @ encoder.text.T
    vectors = frame_vectors[:, 0, :]
    near_pairs = _near_pairs(indices, captures, vectors)
    row_of = {index: row for row, index in enumerate(indices)}
    row_pairs = [(row_of[a], row_of[b]) for a, b in near_pairs]
    views = stabilize_views(views, frame_vectors, row_pairs)
    names = [regional_topics(views[row], features[index][2], features[index][3], thresholds,
                             load_thumbnail=(output / "thumbs" / f"{index + 1}.jpg").read_bytes)
             for row, index in enumerate(indices)]
    reconciled = reconcile_burst_topics(names, frame_vectors, row_pairs)
    reconciled_count = sum(before != after for before, after in zip(names, reconciled, strict=True))
    names, groups, coverage = _overview(reconciled, vectors, views, thresholds)
    named_by_index = dict(zip(indices, names, strict=True))
    groups_by_index = defaultdict(list)
    for group in groups:
        for field in ("members", "representatives"):
            group[field] = [indices[row] for row in group[field]]
        for index in group["members"]:
            groups_by_index[index].append(group["id"])
    if errors:
        failed = sorted(errors)
        groups.append({"id": "errors", "name_zh": "分析失败", "name_en": "Analysis failed", "kind": "error",
                       "members": failed, "count": len(failed), "representatives": []})
        for index in failed:
            groups_by_index[index].append("errors")
    coverage = {key: coverage.get(key, 0) for key in ("fine", "broad", "similar", "pending", "dual")}
    coverage.update(total=len(captures), failed=len(errors))
    assert sum(coverage[key] for key in ("fine", "broad", "similar", "pending", "failed")) == len(captures)
    grouped_at = perf_counter()

    def locator(path):
        root_number, relative = next((i, path.relative_to(root)) for i, root in enumerate(session["roots"])
                                     if path.is_relative_to(root))
        return {"root": root_number, "path": relative.as_posix()}

    rows = [
        {"capture": index, "files": [locator(info.path) for info in files], "topics": named_by_index.get(index, ()),
         "groups": groups_by_index[index], "preview_source": locator(features[index][1]) if index in features else None,
         "thumbnail": f"thumbs/{index + 1}.jpg" if index in features else None, "error": errors.get(index)}
        for index, files in enumerate(captures)
    ]
    review = _review(groups, rows, near_pairs)
    _write_pages(output, groups, rows, review)
    ready_at = perf_counter()
    unchanged = all(scan.files == scan_folder(scan.root).files for scan in scans)
    if not unchanged:
        raise ValueError(f"{session['id']} 的源文件在运行中有变化，此次结果作废。")
    listing = [[(item.path.relative_to(scan.root).as_posix(), item.size_bytes, item.mtime_ns)
                for item in scan.files] for scan in scans]
    report = {
        "id": session["id"], "split": session["split"], "approval": session["approval"],
        "roots": [str(path) for path in session["roots"]], "spec": spec, "files": dict(file_counts),
        "paired": sum(len(items) == 2 for items in captures), "coverage": coverage,
        "burst_topic_adjustments": reconciled_count,
        "timing_seconds": {
            "models": round(model_seconds, 3), "list_files": round(scans_seconds, 3),
            "read_exif_and_pair": round(paired_seconds, 3),
            "encode_and_thumbnails": round(encoded_at - start - scans_seconds - paired_seconds, 3),
            "group": round(grouped_at - encoded_at, 3), "write_pages": round(ready_at - grouped_at, 3),
            "offline_overview_including_model_load": round(ready_at - start + model_seconds, 3),
        },
        "source_listing_sha256": sha256(json.dumps(listing, ensure_ascii=False).encode("utf-8")).hexdigest(),
        "source_listing_unchanged": unchanged,
        "scan_issues": [{"path": str(issue.path), "message": issue.message} for scan in scans for issue in scan.issues],
        "groups": groups, "captures": rows, "review_sample": review, "near_pairs": near_pairs,
    }
    _json(output / "results.json", report)
    print(f"{session['id']} · {coverage} · {report['timing_seconds']['offline_overview_including_model_load']} 秒",
          flush=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", type=Path)
    parser.add_argument("--thresholds", type=Path, help="Optional JSON overrides for the default thresholds")
    sub = parser.add_subparsers(dest="command", required=True)
    freeze = sub.add_parser("freeze")
    freeze.add_argument("--out", type=Path, required=True)
    run = sub.add_parser("run")
    run.add_argument("--manifest", type=Path, required=True)
    run.add_argument("--split", choices=SPLITS, required=True)
    run.add_argument("--out", type=Path, required=True)
    run.add_argument("--lock", type=Path, help="Required for blind runs")
    args = parser.parse_args(argv)
    try:
        overrides = json.loads(args.thresholds.read_text(encoding="utf-8-sig")) if args.thresholds else {}
        thresholds = Thresholds(**overrides)
        if any(type(value) not in (int, float) or not 0 < value < 1 for value in asdict(thresholds).values()):
            raise ValueError("门槛必须是大于 0 且小于 1 的数值。")
        models = model_folder(args.models)
        spec = fingerprint(models, thresholds)
        output = args.out.resolve()
        if args.command == "freeze":
            with output.open("x", encoding="utf-8") as handle:
                json.dump(spec, handle, ensure_ascii=False, indent=2)
            return 0
        if args.split == "blind" and not args.lock:
            raise ValueError("盲测需要预先冻结的 --lock。")
        if args.lock and json.loads(args.lock.read_text(encoding="utf-8-sig")) != spec:
            raise ValueError("词表、模型、门槛或代码与冻结记录不一致。")
        sessions = load_sessions(args.manifest.resolve())
        selected = [session for session in sessions if session["split"] == args.split]
        if not selected:
            raise ValueError(f"没有已授权的 {args.split} 场次。")
        if any(output.is_relative_to(root) for session in sessions for root in session["roots"]):
            raise ValueError("输出目录须位于素材目录之外。")
        if output.exists():
            raise ValueError("请指定全新的输出目录。")
        for session in selected:
            if any(not root.is_dir() for root in session["roots"]):
                raise ValueError(f"素材目录不存在：{session['id']}")
        started = perf_counter()
        encoder = OverviewEncoder(models)
        segmenter = SkyAnalyzer(models / REGION_MODEL) if (models / REGION_MODEL).is_file() else None
        model_seconds = perf_counter() - started
        output.mkdir(parents=True)
        for session in selected:
            run_session(session, output / session["id"], encoder, thresholds, spec, model_seconds, segmenter)
    except (OSError, ValueError, KeyError, TypeError, ImportError, RuntimeError) as exc:
        parser.exit(2, f"验证失败：{exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
