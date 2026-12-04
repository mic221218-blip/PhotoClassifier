"""Try names for existing unnamed groups using their frozen local thumbnails."""
from __future__ import annotations

import argparse
from hashlib import sha256
from html import escape
import json
from os.path import relpath
from pathlib import Path
from time import perf_counter
from urllib.parse import quote

from src.sky_ai import MODEL_FILE, SkyAnalyzer
from src.subject_models import find_models
from src.subject_overview import BROAD_KEYS, FAMILY_COLUMNS, FAMILY_OF, FINE_KEYS, TOPICS, OverviewEncoder, Thresholds
from src.subject_regions import PEOPLE, STRUCTURE, VEGETATION, WATER
from src.subject_validation import fingerprint
from src.subject_vocabulary import CO_SUBJECTS, FAMILIES


# Only families for which the pinned segmenter offers direct pixel evidence.
MASKS = {
    "built": (STRUCTURE, 0.12),
    "people": (PEOPLE, 0.12),
    "plants": (VEGETATION, 0.25),
    "water": (WATER, 0.18),
}


def mirrored_shoreline(image):
    """Look for horizontally aligned detail repeated upside down across a waterline."""
    import numpy as np

    with image.convert("L") as gray, gray.resize((64, 48)) as small:
        pixels = np.asarray(small, dtype=np.float32) / 255
    # Remove horizontal bands and gradients in overall brightness before comparing.
    pixels = pixels - pixels.mean(axis=1, keepdims=True)
    for line in range(12, 37):
        above = pixels[line-12:line]
        below = pixels[line:line+12]
        scale = np.linalg.norm(above) * np.linalg.norm(below)
        if min(above.std(), below.std()) < 0.035:
            continue
        mirror = (above[::-1] * below).sum() / scale
        upright = (above * below).sum() / scale
        shifted = (np.roll(above[::-1], 16, axis=1) * below).sum() / scale
        if mirror >= 0.58 and mirror >= max(upright, shifted) + 0.12:
            return True
    return False


def supported_names(image, encoder, segmenter, thresholds):
    classes = segmenter.segment(image)
    fractions = encoder.np.bincount(classes.ravel(), minlength=150) / classes.size
    views = encoder.image_vectors(image) @ encoder.text.T
    scores = views.mean(axis=0)
    fine_best = max(scores[:len(FINE_KEYS)])
    candidates = {}
    for family, (classes_for_family, min_area) in MASKS.items():
        if fractions[list(classes_for_family)].sum() < min_area:
            continue
        columns = FAMILY_COLUMNS[family]
        first, second = sorted(columns, key=scores.__getitem__, reverse=True)[:2]
        broad = len(FINE_KEYS) + BROAD_KEYS.index(family)
        evidence = views[:, [first, broad]].max(axis=1).min()
        if evidence < max(thresholds.broad_min, scores[-1] + thresholds.consensus_unclear_gap,
                          fine_best - 0.030):
            continue
        candidates[family] = float(evidence)
        if (family != "people" and views[:, first].min() >= thresholds.fine_min
                and scores[first] >= fine_best - thresholds.fine_gap
                and scores[first] - scores[second] >= thresholds.fine_gap):
            candidates[FINE_KEYS[first]] = float(scores[first])
    # A dark reflection can be segmented as the reflected trees or buildings.
    # Require both reflection-specific text and an independent geometric cue.
    reflection = FINE_KEYS.index("reflection")
    reflection_score = float(views[:, reflection].min())
    if ("reflection" not in candidates and reflection_score >= thresholds.fine_min
            and scores[reflection] >= max(scores[FAMILY_COLUMNS["water"]])
            and scores[reflection] >= max(fine_best - thresholds.fine_gap, scores[-1] + thresholds.unclear_gap)
            and mirrored_shoreline(image)):
        candidates["water"] = max(candidates.get("water", 0), reflection_score)
        candidates["reflection"] = reflection_score
    return candidates


def common_names(evidence):
    """A specific title requires support in every member, including non-cover frames."""
    if not evidence:
        return []
    shared = set.intersection(*(set(frame) for frame in evidence))
    choices = []
    for family in MASKS:
        if family not in shared:
            continue
        details = [key for key in FINE_KEYS if FAMILY_OF[key] == family and key in shared]
        label = details[0] if details else family
        choices.append((min(frame[family] for frame in evidence), family, label))
    choices.sort(reverse=True)
    if not choices:
        return []
    _, first_family, first_label = choices[0]
    for _, family, label in choices[1:]:
        if frozenset((first_family, family)) in CO_SUBJECTS:
            return [first_label, label]
    return [first_label]


def evaluate(folder, report, encoder, segmenter):
    from PIL import Image

    groups = []
    start = perf_counter()
    thresholds = Thresholds(**report["spec"]["thresholds"])
    for group in report["groups"]:
        if group["kind"] != "similar":
            continue
        evidence = []
        for i in group["members"]:
            with Image.open(folder / report["captures"][i]["thumbnail"]) as thumbnail:
                with thumbnail.convert("RGB") as image:
                    evidence.append(supported_names(image, encoder, segmenter, thresholds))
        names = common_names(evidence)
        groups.append({"id": group["id"], "members": group["members"], "suggested": names})
    return {"session": report["id"], "source_listing_sha256": report["source_listing_sha256"],
            "baseline_spec": report["spec"], "groups": groups, "seconds": round(perf_counter() - start, 2)}


def write_comparison(folder, report, result, destination):
    def link(path):
        try:
            return quote(Path(relpath(path, destination.parent)).as_posix(), safe="/")
        except ValueError:  # relative links cannot cross Windows drive letters
            return path.resolve().as_uri()

    def picture(index):
        thumb = link(folder / report["captures"][index]["thumbnail"])
        return f'<a href="{thumb}"><img src="{thumb}" loading="lazy" alt="样片 {index+1}"></a>'

    original = {g["id"]: g for g in report["groups"]}
    titles = {**FAMILIES, **TOPICS}
    sections = []
    for group in result["groups"]:
        if not group["suggested"]:
            continue
        previous = original[group["id"]]
        name = "、".join(titles[k].zh for k in group["suggested"])
        members = group["members"]
        covers = "".join(picture(i) for i in previous["representatives"])
        contents = "".join(picture(i) for i in members)
        sections.append(f'<section><h2>{escape(name)} · {len(members)} 次拍摄</h2>'
                        f'<p>原组名「{escape(previous["name_zh"])}」</p>{covers}'
                        f'<details><summary>查看组内全部照片</summary>{contents}</details></section>')
    total = len(result["groups"])
    page = ('<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1"><title>候选分组名称</title>'
            '<style>body{max-width:62rem;margin:2rem auto;padding:0 1rem;font:1rem/1.6 system-ui}'
            'img{height:8rem;max-width:100%;object-fit:contain;margin:.2rem}summary{cursor:pointer}'
            'section{border-top:1px solid #bbb;padding-bottom:1rem}</style>'
            f'<h1>候选分组名称</h1><p>原有 {total} 个相似画面组，本次为其中 {len(sections)} 个提出名称。</p>'
            f'<p><a href="{link(folder / "overview.html")}">查看原版整场分组</a></p>'
            + "".join(sections) + '</html>')
    destination.write_text(page, encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", type=Path, nargs="+", help="Local frozen validation output directories")
    parser.add_argument("--out", type=Path, required=True, help="New directory for the comparison results")
    args = parser.parse_args()
    sessions = [json.loads((p / "results.json").read_text(encoding="utf-8")) for p in args.sessions]
    ids = [s["id"] for s in sessions]
    if len(set(ids)) != len(ids) or any(not i or Path(i).name != i or i in {".", ".."} for i in ids):
        parser.error("Expected distinct session IDs usable as filenames")
    models = find_models()
    spec = fingerprint(models, Thresholds(**sessions[0]["spec"]["thresholds"]))
    if any(s["spec"] != spec for s in sessions):
        parser.error("Inputs must match the local frozen classifier, thresholds and model weights")
    out = args.out.resolve()
    inputs = [*args.sessions, *(Path(root) for s in sessions for root in s["roots"])]
    if any(out.is_relative_to(path.resolve()) for path in inputs):
        parser.error("Choose an output directory outside the photos and frozen session reports")
    encoder = OverviewEncoder(models)
    segmenter = SkyAnalyzer(models / MODEL_FILE)
    args.out.mkdir(parents=True, exist_ok=False)
    method_digest = sha256(Path(__file__).read_text(encoding="utf-8").encode("utf-8")).hexdigest()
    for folder, report in zip(args.sessions, sessions, strict=True):
        result = evaluate(folder, report, encoder, segmenter)
        result["method_sha256"] = method_digest
        groups = result["groups"]
        path = args.out / (result["session"] + ".json")
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        write_comparison(folder, report, result, path.with_suffix(".html"))
        print(f"{result['session']}: {sum(bool(g['suggested']) for g in groups)}/{len(groups)} groups, "
              f"{result['seconds']:.2f}s", flush=True)


if __name__ == "__main__":
    main()
