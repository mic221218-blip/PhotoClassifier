"""Use localized visual evidence to distinguish a subject from its setting."""
from __future__ import annotations

from dataclasses import dataclass

from src.subject_overview import BROAD_KEYS, FAMILY_OF, FINE_KEYS, select_topics
from src.subject_vocabulary import CO_SUBJECTS

# Class IDs from the pinned ADE20K segmenter. Walls, floors and sky alone
# are weak evidence for the subject of a photograph.
PEOPLE = (12,)
ANIMALS = (126,)
STRUCTURE = (1, 25, 48, 61, 79, 84)
STAIRS = (53, 59, 96, 121)
VEGETATION = (4, 17, 66, 72)
WATER = (21, 26, 60, 109, 113, 128)
DISPLAY = (15, 22, 40, 41, 43, 55, 67, 76, 98, 103, 108, 125, 132, 135, 137, 142)
FAMILY_KEYS = {family: [i for i, key in enumerate(FINE_KEYS) if FAMILY_OF[key] == family]
               for family in BROAD_KEYS}
WATER_SCENE_COLUMNS = [FINE_KEYS.index(key) for key in ("still_water", "flowing_water", "river", "sea", "reflection")]
WATER_SCENE_COLUMNS.append(len(FINE_KEYS) + BROAD_KEYS.index("water"))
WATERBIRD_COLUMN = FINE_KEYS.index("waterbird")
MOON_COLUMN = FINE_KEYS.index("moon")
DUSK_COLUMN = FINE_KEYS.index("dawn_dusk")
CEREMONY_COLUMN = FINE_KEYS.index("ceremony")
REFLECTION_COLUMN = FINE_KEYS.index("reflection")


@dataclass(frozen=True)
class Region:
    family: str
    box: tuple[float, float, float, float]
    areas: dict[str, float]
    warm_sky: float | None = None


def locate_subject(classes, image=None):
    """Find a visible foreground region; return its bounds in oriented image coordinates."""
    import numpy as np

    histogram = np.bincount(classes.ravel(), minlength=150) / classes.size

    def area(ids):
        return float(histogram[list(ids)].sum())

    areas = {"people": area(PEOPLE), "animals": area(ANIMALS), "built": area(STRUCTURE),
             "water": area(WATER), "plants": area(VEGETATION), "sky": area((2,)),
             "stairs": area(STAIRS), "objects": area(DISPLAY)}
    h, w = classes.shape
    center = classes[h // 4:3 * h // 4, w // 4:3 * w // 4]
    distant_figure = (areas["people"] >= 0.035 and areas["sky"] >= 0.18 and areas["plants"] < 0.45
                      and np.count_nonzero(center == PEOPLE[0]) >= classes.size * 0.015)
    # An architectural detail can fill little of a frame bounded by walls.
    if areas["stairs"] >= 0.020 and area((0, 3, 5)) >= 0.40:
        family, ids = "stairs", STAIRS
    elif areas["animals"] >= 0.018:
        family, ids = "animals", ANIMALS
    elif areas["people"] >= 0.12 or distant_figure:
        family, ids = "people", PEOPLE
    elif areas["objects"] >= 0.009 and areas["water"] >= 0.28:
        family, ids = "objects", DISPLAY
    elif areas["built"] >= 0.09 or (areas["built"] >= 0.025 and areas["water"] >= 0.18):
        family, ids = "built", STRUCTURE
    elif areas["plants"] >= 0.19 and areas["water"] >= 0.15:
        family, ids = "plants", VEGETATION
    elif areas["water"] >= 0.42:
        family, ids = "water", WATER
    elif areas["plants"] >= 0.40 or (areas["plants"] >= 0.18 and areas["sky"] >= 0.25):
        family, ids = "plants", VEGETATION
    else:
        return None
    y, x = np.nonzero(np.isin(classes, ids))
    # Trim isolated pixels and keep context on each side of the subject.
    x0, x1 = np.quantile(x, (0.02, 0.98))
    y0, y1 = np.quantile(y, (0.02, 0.98))
    dx, dy = max(w * 0.045, (x1 - x0) * 0.14), max(h * 0.045, (y1 - y0) * 0.14)
    box = (max(0., (x0 - dx) / w), max(0., (y0 - dy) / h),
           min(1., (x1 + 1 + dx) / w), min(1., (y1 + 1 + dy) / h))
    warm = None
    if image is not None and areas["sky"] >= 0.17:
        with image.resize((w, h)) as small:
            sky = np.asarray(small, dtype=np.float32)[classes == 2]
        red, green, blue = sky.T
        warm = float(((red > green * 1.06) & (green > blue * 1.07)).mean())
    return Region(family, box, areas, warm)


def crop_subject(image, region):
    from math import ceil, floor
    left, top, right, bottom = region.box
    return image.crop((floor(left * image.width), floor(top * image.height),
                       ceil(right * image.width), ceil(bottom * image.height)))


def _family(key):
    return FAMILY_OF.get(key, key)


def _regional_label(family, local, whole, thresholds):
    """Require text evidence from the crop as well as the pixel mask."""
    indices = FAMILY_KEYS[family]
    first, second = sorted(indices, key=lambda i: local[i], reverse=True)[:2]
    fine = local[:len(FINE_KEYS)]
    if (local[first] < thresholds.fine_min or local[first] < fine.max() - 0.023
            or local[first] < local[-1] + thresholds.consensus_unclear_gap):
        return None
    key = FINE_KEYS[first]
    if (local[first] >= fine.max() - 0.004 and local[first] - local[second] >= thresholds.fine_gap
            and whole[first] >= thresholds.fine_min - thresholds.fine_view_slack):
        return key
    return family


def _canopy_topics(base, whole, local, region, thresholds):
    """Retain foliage in a sky composition when the mask and plant scores agree."""
    if region.areas["plants"] < 0.18 or region.areas["people"] >= 0.09:
        return None
    columns = FAMILY_KEYS["plants"]
    if (whole[columns].max() < thresholds.fine_min - thresholds.fine_view_slack
            or local[columns].max() < thresholds.broad_min
            or local[columns].max() < local[-1] + thresholds.consensus_unclear_gap):
        return None
    leaf = next((key for key in base if _family(key) == "plants"), None)
    leaf = leaf or _regional_label("plants", local, whole, thresholds) or "plants"
    if region.areas["sky"] >= 0.10:
        # A well-supported moon or warm sunset can be framed by foliage.
        for key, column in (("moon", MOON_COLUMN), ("dawn_dusk", DUSK_COLUMN)):
            if key == "dawn_dusk" and (region.warm_sky or 0.) < 0.18:
                continue
            supported_sky = (base and _family(base[0]) == "sky") or (
                not base and whole[column] >= local[column] + 0.008
            )
            if (supported_sky and whole[column] >= thresholds.fine_min
                    and whole[column] >= whole[:len(FINE_KEYS)].max() - 0.005):
                return (key, leaf)
    if region.areas["plants"] >= 0.55 and local[columns].max() >= local[:len(FINE_KEYS)].max() - 0.025:
        # A dominant canopy with scattered visitors gives little evidence for
        # a ceremony. Sun shining through the trees need not be a sunset.
        if not base or base[0] == "ceremony" or (
            base[0] in ("sky", "dawn_dusk") and (region.warm_sky or 0.) < 0.18
        ):
            return (leaf,)
        if base == ("reflection",):
            return ("reflection", leaf)
    return None


def mirrored_shoreline(image):
    """Look for detail repeated upside down and aligned across a waterline."""
    import numpy as np

    with image.convert("L") as gray, gray.resize((64, 48)) as small:
        pixels = np.asarray(small, dtype=np.float32) / 255
    pixels -= pixels.mean(axis=1, keepdims=True)
    for line in range(12, 37):
        above = pixels[line - 12:line]
        below = pixels[line:line + 12]
        if min(above.std(), below.std()) < 0.035:
            continue
        scale = np.linalg.norm(above) * np.linalg.norm(below)
        mirror = (above[::-1] * below).sum() / scale
        upright = (above * below).sum() / scale
        shifted = (np.roll(above[::-1], 16, axis=1) * below).sum() / scale
        if mirror >= 0.58 and mirror >= max(upright, shifted) + 0.12:
            return True
    return False


def regional_topics(view_scores, region, local, thresholds, *, load_thumbnail=None):
    base = select_topics(view_scores, thresholds)
    if region is None:
        return base
    whole = view_scores.mean(axis=0)
    names = _regional_topics(base, whole, region, local, thresholds)
    areas = region.areas
    if region.family == "people" and "ceremony" in names:
        # A crop of bystanders may support people without establishing a ceremony.
        if local[CEREMONY_COLUMN] < thresholds.fine_min or (
            areas["plants"] >= 0.55 and areas["people"] < 0.25
        ):
            return tuple("people" if name == "ceremony" else name for name in names)
    if region.family == "built" and "moon" in names and areas["built"] >= 2 * areas["sky"]:
        # If the moon score grows in a building crop, it may describe a roof detail.
        if (local[MOON_COLUMN] >= whole[MOON_COLUMN]
                and whole[FAMILY_KEYS["built"]].max() >= thresholds.fine_min
                and local[FAMILY_KEYS["built"]].max() >= thresholds.fine_min):
            return ("built",)
    if not names and region.family == "built" and areas["plants"] >= 0.55:
        if (whole[FAMILY_KEYS["built"]].max() >= thresholds.fine_min
                and whole[FAMILY_KEYS["plants"]].max() >= thresholds.fine_min
                and local[FAMILY_KEYS["built"]].max() >= thresholds.broad_min):
            return ("plants", "built")
    if region.family == "plants":
        reflection = _plant_reflection(names, view_scores, whole, region, local, thresholds, load_thumbnail)
        if reflection:
            return reflection
        plant_score = whole[FAMILY_KEYS["plants"]].max()
        if (not names and areas["plants"] >= 0.65 and areas["people"] < 0.09
                and plant_score >= max(thresholds.fine_min, whole[-1] + thresholds.unclear_gap)
                and local[FAMILY_KEYS["plants"]].max() >= thresholds.fine_min):
            return ("plants",)
    return names


def _plant_reflection(names, views, whole, region, local, thresholds, load_thumbnail):
    if (load_thumbnail is None or region.areas["water"] < 0.12 or region.areas["plants"] < 0.25
            or region.areas["people"] >= 0.09 or "reflection" in names):
        return None
    if any(_family(name) not in ("plants", "water") for name in names):
        return None
    score = whole[REFLECTION_COLUMN]
    if (score < max(thresholds.fine_min, whole[-1] + thresholds.consensus_unclear_gap)
            or score < whole[:len(FINE_KEYS)].max() - thresholds.fine_gap
            or views[:, REFLECTION_COLUMN].min() < thresholds.broad_min
            or local[FAMILY_KEYS["plants"]].max() < thresholds.fine_min):
        return None
    from io import BytesIO
    from PIL import Image

    try:
        with Image.open(BytesIO(load_thumbnail())) as image:
            if not mirrored_shoreline(image):
                return None
    except OSError:
        return None
    plants = next((name for name in names if _family(name) == "plants"), "plants")
    return (plants, "reflection")


def _regional_topics(base, whole, region, local, thresholds):
    family = region.family
    if region.areas["water"] >= 0.42:
        water = whole[WATER_SCENE_COLUMNS].max()
        if (water >= thresholds.fine_min and "waterbird" in base
                and region.areas["animals"] < 0.012 and whole[WATERBIRD_COLUMN] - water < 0.035):
            # Ripples and splashes can look like a distant bird. Retain
            # strong text evidence so a missed mask can still name a bird.
            base = tuple(key for key in base if key != "waterbird") or ("water",)
        if family == "plants" and all(_family(key) in ("plants", "water") for key in base):
            plant_columns = FAMILY_KEYS["plants"]
            if (water >= max(thresholds.fine_min, whole[plant_columns].max() + 0.010)
                    and local[WATER_SCENE_COLUMNS].max() >= local[plant_columns].max() + 0.009):
                return tuple(key for key in base if _family(key) == "water") or ("water",)
    if family == "water":
        return base
    if family == "stairs":
        # The mask identifies the structure. The crop or the composition
        # must also support architecture before replacing a texture label.
        columns = FAMILY_KEYS["built"]
        if max(local[columns].max(), whole[columns].max()) >= thresholds.fine_min:
            return ("built",)
        return base
    if family == "plants":
        canopy = _canopy_topics(base, whole, local, region, thresholds)
        if canopy:
            return canopy
    anchor = _regional_label(family, local, whole, thresholds)
    if family == "objects":
        # Floating installations can look like boats. The outline alone is
        # insufficient evidence for that name.
        boat = FINE_KEYS.index("boats")
        alternatives = max(local[i] for i in range(len(FINE_KEYS)) if i != boat)
        if local[boat] >= max(thresholds.fine_min, alternatives + thresholds.fine_gap * 2):
            anchor = "boats"
        elif local[boat] >= thresholds.fine_min and anchor is None:
            anchor = "objects"
    if (family == "people" and anchor is None and region.areas["people"] >= 0.22
            and local[FAMILY_KEYS["people"]].max() >= max(thresholds.broad_min, local[-1] + 0.005)
            and local[FAMILY_KEYS["people"]].max() >= local[:len(FINE_KEYS)].max() - 0.012):
        anchor = "people"
    if (family == "people" and not base and region.areas["people"] >= 0.22
            and local[FAMILY_KEYS["people"]].max() >= max(local[:-1]) - 0.003
            and local[FAMILY_KEYS["people"]].max() >= max(thresholds.broad_min - 0.014, local[-1] + 0.006)
            and whole[FAMILY_KEYS["people"]].max() >= thresholds.broad_min - 0.014):
        # A large person mask and two agreeing views can support the family
        # when no particular activity is identifiable.
        anchor = anchor or "people"
    if (family == "people" and region.areas["people"] < 0.22 and region.areas["sky"] >= 0.18
            and local[FAMILY_KEYS["people"]].max() >= thresholds.broad_min
            and local[FAMILY_KEYS["people"]].max() >= local[:len(FINE_KEYS)].max() - thresholds.fine_view_slack
            and whole[FAMILY_KEYS["people"]].max() >= thresholds.broad_min):
        # For a smaller visible figure, prefer a broad group when action,
        # ceremony and props are hard to distinguish.
        if not base or _family(base[0]) != "people" or base == ("ceremony",):
            return ("people",)
    if anchor is None:
        return base
    if family == "people" and base and _family(base[0]) == "objects":
        # Statuary and pictures of people can produce person-shaped masks.
        if max(whole[FAMILY_KEYS["people"]]) + 0.012 < max(whole[FAMILY_KEYS["objects"]]):
            return base
    if family == "people" and base and _family(base[0]) == "people":
        if base == ("ceremony",) and region.areas["people"] > 0.5:
            # A frame filled by a figure has little context to identify the event.
            return ("people",)
        return base
    if family == "animals" and base and _family(base[0]) == "animals":
        return base

    # Dusk-colored skylines can outscore architecture even when the sky is
    # almost entirely grey. Require visible warm sky for this extra label.
    if family == "built" and region.warm_sky is not None and region.warm_sky < 0.16:
        base = tuple(key for key in base if key != "dawn_dusk")
    background = _background_label(anchor, base, whole, local, region, thresholds)
    if background:
        return (anchor, background)
    if base and _family(base[0]) == family:
        return base if base[0] != family else (anchor,)
    if base and family in ("built", "plants") and _family(base[0]) not in ("built", "plants", "water", "sky"):
        return base
    if base and family in ("built", "plants") and anchor == family:
        return base
    return (anchor,)


def _background_label(anchor, base, whole, local, region, thresholds):
    """Select a second subject only with independent support outside the crop."""
    background_candidates = []
    for context in ("water", "sky", "plants", "built"):
        if (context == region.family or region.areas[context] < 0.17
                or frozenset((_family(anchor), context)) not in CO_SUBJECTS):
            continue
        candidates = FAMILY_KEYS[context]
        top = max(candidates, key=whole.__getitem__)
        if FINE_KEYS[top] == "boats":
            continue
        named_context = next((key for key in base if _family(key) == context), None)
        distinct_evidence = whole[top] >= local[top] + 0.009
        if context == "sky" and not named_context:
            continue
        if context == "plants" and region.family in ("people", "animals") and named_context not in FINE_KEYS:
            continue
        if (whole[top] >= max(thresholds.fine_min + 0.005, whole[:len(FINE_KEYS)].max() - 0.015)
                and (distinct_evidence or (named_context and whole[top] >= local[top] + 0.003))):
            label = named_context or context
            background_candidates.append((whole[top], label))
    return max(background_candidates)[1] if background_candidates else None
