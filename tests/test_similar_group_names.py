from types import SimpleNamespace

import pytest

from src.subject_overview import BROAD_KEYS, FINE_KEYS, Thresholds
from tools.evaluate_similar_group_names import common_names, supported_names


def test_group_name_requires_agreement_from_non_cover_frames():
    reflection = {"reflection": .28, "water": .28, "plants": .25}
    assert common_names([reflection, reflection]) == ["reflection", "plants"]
    assert common_names([reflection, {"water": .25}, reflection]) == ["water"]
    assert common_names([reflection, {}, reflection]) == []


def test_mirrored_scene_needs_reflection_specific_text_and_geometry():
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    keys = (*FINE_KEYS, *BROAD_KEYS, "unclear")
    scores = np.full((2, len(keys)), .18)
    encoder = SimpleNamespace(np=np, text=np.eye(len(keys)), image_vectors=lambda image: scores)
    # No water pixels found by the segmenter. Only the reflection exception can fire.
    segmenter = SimpleNamespace(segment=lambda image: np.zeros((16, 16), dtype=int))
    top = np.random.default_rng(42).integers(0, 255, size=(24, 64), dtype=np.uint8)
    with Image.fromarray(np.vstack([top, top[::-1]])) as reflected, Image.new("L", (64, 48), 140) as flat:
        scores[:, keys.index("still_water")] = .30
        assert supported_names(reflected, encoder, segmenter, Thresholds()) == {}
        scores[:, keys.index("reflection")] = .34
        assert set(supported_names(reflected, encoder, segmenter, Thresholds())) == {"water", "reflection"}
        assert supported_names(flat, encoder, segmenter, Thresholds()) == {}

    segmenter = SimpleNamespace(segment=lambda image: np.full((16, 16), 12))
    scores[:] = .18
    scores[:, keys.index("ceremony")] = .32
    with Image.new("RGB", (64, 48)) as image:
        assert set(supported_names(image, encoder, segmenter, Thresholds())) == {"people"}
