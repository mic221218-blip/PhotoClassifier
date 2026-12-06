import json
from io import BytesIO
from pathlib import Path

import pytest

from src.photo_info import PhotoInfo
from src.subject_overview import BROAD_KEYS, FINE_KEYS, Thresholds, select_topics, similarity_groups
from src.subject_regions import crop_subject, locate_subject, regional_topics
from src.subject_validation import capture_files, load_sessions, reconcile_burst_topics, stabilize_views


def _scores(**values):
    np = pytest.importorskip("numpy")
    keys = (*FINE_KEYS, *BROAD_KEYS, "unclear")
    scores = np.full((2, len(keys)), 0.18)
    for key, score in values.items():
        scores[:, keys.index(key)] = score
    return scores


def test_specific_singleton_and_broad_fallback():
    thresholds = Thresholds()
    assert select_topics(_scores(waterbird=0.31, bird=0.28), thresholds) == ("waterbird",)
    assert select_topics(_scores(waterbird=0.275, bird=0.271, animals=0.269), thresholds) == ("animals",)
    assert select_topics(_scores(waterbird=0.258, unclear=0.253), thresholds) == ()


def test_two_labels_need_different_view_evidence_and_compatible_subjects():
    thresholds = Thresholds()
    assert select_topics(_scores(still_water=(0.317, 0.285), dawn_dusk=(0.289, 0.306)), thresholds) == (
        "still_water", "dawn_dusk",
    )
    assert len(select_topics(_scores(still_water=0.301, dawn_dusk=0.298), thresholds)) < 2
    assert len(select_topics(_scores(waterbird=(0.317, 0.285), bird=(0.289, 0.306)), thresholds)) < 2


def test_similarity_does_not_merge_through_a_chain():
    np = pytest.importorskip("numpy")
    angles = np.radians([0, 20, 40, 120])
    vectors = np.column_stack((np.cos(angles), np.sin(angles)))
    assert similarity_groups(vectors, [0, 1, 2, 3], 0.90) == [[0, 1]]


def test_raw_jpeg_pairing_keeps_ambiguous_or_conflicting_records_separate(tmp_path):
    def file(parent, name, category, time="2026-11-24 12:00:00"):
        return PhotoInfo(tmp_path / parent / name, category, 1, taken_at=time, camera_model="camera")

    jpeg = file("JPEG", "dsc001.jpg", "jpeg")
    raw = file("RAW", "DSC001.NEF", "nef")
    extra_jpeg = file("RAW", "DSC001.jpeg", "jpeg")
    different_time = file("RAW", "DSC001.NEF", "nef", "2026-11-24 12:01:00")
    different_folder = file("other", "DSC001.NEF", "nef")
    assert capture_files([raw, jpeg]) == [(jpeg, raw)]
    assert len(capture_files([raw, jpeg, extra_jpeg])) == 3
    assert len(capture_files([jpeg, different_time])) == 2
    assert len(capture_files([jpeg, different_folder])) == 2


def test_manifest_rejects_overlapping_session_roots(tmp_path):
    manifest = tmp_path / "sessions.json"
    manifest.write_text(json.dumps({"sessions": [
        {"id": "one", "split": "development", "approval": "approved", "roots": ["same"]},
        {"id": "two", "split": "blind", "approval": "approved", "roots": [str(Path("same") / "other")]},
    ]}), encoding="utf-8")
    with pytest.raises(ValueError, match="重叠"):
        load_sessions(manifest)


def test_structural_detail_can_override_texture_but_a_wall_alone_cannot():
    np = pytest.importorskip("numpy")
    scores = _scores(surface=.29, interior=.258)
    mask = np.zeros((128, 128), dtype=int)
    assert regional_topics(scores, locate_subject(mask), None, Thresholds()) == ("surface",)
    mask[83:105, 52:92] = 59
    assert regional_topics(scores, locate_subject(mask), scores[0], Thresholds()) == ("built",)


def test_local_building_with_independent_water_evidence_keeps_both_subjects():
    np = pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image")
    mask = np.full((128, 128), 21)
    mask[48:83, 40:86] = 1
    region = locate_subject(mask)
    with image.new("RGB", (1, 7)) as tiny, crop_subject(tiny, region) as crop:
        assert crop.width == 1 and crop.height >= 1
    views = _scores(still_water=.285, pavilion=.273)
    local = _scores(pavilion=.30, still_water=.25)[0]
    assert regional_topics(views, region, local, Thresholds()) == ("pavilion", "still_water")


def test_temporal_support_stops_at_different_center_crop_or_absent_pair():
    np = pytest.importorskip("numpy")
    views = np.arange(5, dtype=np.float32).reshape(5, 1, 1)
    vectors = np.zeros((5, 2, 2), dtype=np.float32)
    vectors[:, :, 0] = 1
    vectors[3, 1] = [0, 1]
    pooled = stabilize_views(views, vectors, [(0, 1), (1, 2), (2, 3)])
    assert np.allclose(pooled.ravel(), [1/3, 1, 5/3, 3, 4])
    assert np.array_equal(views.ravel(), np.arange(5))


def test_dusk_as_a_second_subject_needs_warm_light_in_the_sky_region():
    np = pytest.importorskip("numpy")
    image = pytest.importorskip("PIL.Image")
    mask = np.full((128, 128), 1)
    mask[:70] = 2
    views = _scores(dawn_dusk=.29, skyline=.268)
    local = _scores(skyline=.309, dawn_dusk=.255)[0]
    for sky, expected in [("#999999", ("skyline",)), ("#e79854", ("skyline", "dawn_dusk"))]:
        with image.new("RGB", (128, 128), "#e79854") as frame:
            frame.paste(sky, (0, 0, 128, 70))
            region = locate_subject(mask, frame)
            assert regional_topics(views, region, local, Thresholds()) == expected


def test_vegetation_behind_a_person_needs_its_own_specific_label():
    np = pytest.importorskip("numpy")
    mask = np.full((128, 128), 4)
    mask[30:100, 30:100] = 12
    views = _scores(trees=.264, leaves=.263, plants=.260)
    local = _scores(candid=.304, trees=.23)[0]
    assert regional_topics(views, locate_subject(mask), local, Thresholds()) == ("people",)


def test_waterbird_needs_more_than_ripples_with_a_weak_text_margin():
    np = pytest.importorskip("numpy")
    mask = np.full((128, 128), 21)
    views = _scores(waterbird=.285, water=.266, still_water=.269)
    assert regional_topics(views, locate_subject(mask), None, Thresholds()) == ("water",)
    stronger = _scores(waterbird=.321, water=.266, still_water=.269)
    assert regional_topics(stronger, locate_subject(mask), None, Thresholds()) == ("waterbird",)
    mask[38:66, 46:80] = 126
    assert regional_topics(views, locate_subject(mask), views[0], Thresholds()) == ("waterbird",)


def test_splash_can_keep_water_without_a_weak_plant_label():
    np = pytest.importorskip("numpy")
    mask = np.full((128, 128), 21)
    mask[:28] = 17
    local = _scores(water=.279, plants=.260, trees=.255)[0]
    views = _scores(water=.283, waterbird=.280, flowing_water=.265, trees=.257)
    assert regional_topics(views, locate_subject(mask), local, Thresholds()) == ("water",)


def test_burst_topics_require_pairwise_similarity_and_a_shared_family():
    np = pytest.importorskip("numpy")
    angles = np.radians([0, 10, 20, 30, 40])
    vectors = np.repeat(np.column_stack((np.cos(angles), np.sin(angles)))[:, None, :], 2, axis=1)
    pairs = [(i, i + 1) for i in range(4)]
    names = [("built",), ("skyline",), ("pavilion",), ("water",), ()]
    assert reconcile_burst_topics(names, vectors, pairs) == [
        ("built",), ("built",), ("pavilion",), ("water",), (),
    ]


def test_burst_topics_keep_consensus_and_omit_disputed_secondary():
    np = pytest.importorskip("numpy")
    vectors = np.ones((3, 2, 1))
    pairs = [(0, 1), (1, 2)]
    names = [("built", "water"), ("skyline", "water"), ("skyline",)]
    assert reconcile_burst_topics(names, vectors, pairs) == [("skyline",)] * 3
    names[2] = ("skyline", "water")
    assert reconcile_burst_topics(names, vectors, pairs) == [("skyline", "water")] * 3


def test_moon_can_share_a_grouped_photo_with_foreground_foliage():
    np = pytest.importorskip("numpy")
    classes = np.full((128, 128), 2)
    classes[60:, :] = 4
    region = locate_subject(classes)
    views = _scores(moon=.31, leaves=.25)
    foliage = _scores(leaves=.30, moon=.22)[0]
    assert regional_topics(views, region, foliage, Thresholds()) == ("moon", "leaves")
    # A vegetation mask on its own is insufficient to add a label.
    assert regional_topics(views, region, _scores(moon=.30)[0], Thresholds()) == ("moon",)


def test_wide_ceremony_caption_needs_support_from_the_people_crop():
    np = pytest.importorskip("numpy")
    classes = np.full((100, 100), 0)
    classes[30:70, 22:78] = 12
    region = locate_subject(classes)
    views = _scores(ceremony=.269, candid=.254)
    assert regional_topics(views, region, _scores(ceremony=.246, candid=.243)[0], Thresholds()) == ("people",)
    assert regional_topics(views, region, _scores(ceremony=.279, candid=.244)[0], Thresholds()) == ("ceremony",)


def test_moon_caption_that_is_stronger_in_a_building_crop_falls_back_to_architecture():
    np = pytest.importorskip("numpy")
    classes = np.full((100, 100), 1)
    classes[:15] = 2
    region = locate_subject(classes)
    views = _scores(moon=.275, pavilion=.262)
    assert regional_topics(views, region, _scores(moon=.283, pavilion=.270)[0], Thresholds()) == ("built",)
    assert regional_topics(views, region, _scores(moon=.248, pavilion=.221)[0], Thresholds()) == ("moon",)


def test_water_reflection_requires_mirrored_detail_and_preserves_plant_topic():
    np = pytest.importorskip("numpy")
    Image = pytest.importorskip("PIL.Image")
    classes = np.full((48, 64), 21)
    classes[:25, :] = 4
    region = locate_subject(classes)
    views = _scores(reflection=.281, trees=.289)
    local = _scores(trees=.302, reflection=.234)[0]
    details = np.random.default_rng(0).integers(0, 256, (24, 64), dtype=np.uint8)
    expected = ("trees", "reflection")
    assert regional_topics(views, region, local, Thresholds()) == ("trees", "water")
    for other_half, labels in [(details[::-1], expected), (np.roll(details, 16, axis=1), ("trees", "water"))]:
        with Image.fromarray(np.vstack((details, other_half))) as thumbnail, BytesIO() as buffer:
            thumbnail.save(buffer, format="JPEG")
            assert regional_topics(views, region, local, Thresholds(), load_thumbnail=buffer.getvalue) == labels


def test_centered_figure_in_a_wide_view_can_override_a_weak_prop_label():
    np = pytest.importorskip("numpy")
    classes = np.full((128, 128), 2)
    classes[48:80, 51:77] = 12
    region = locate_subject(classes)
    views = _scores(sculpture=.26, performance=.242)
    local = _scores(sculpture=.26, performance=.252)[0]
    assert region.family == "people"
    assert regional_topics(views, region, local, Thresholds()) == ("people",)
    peripheral = np.roll(classes, 50, axis=1)
    assert locate_subject(peripheral) is None


def test_visible_person_can_receive_a_broad_label_when_activity_is_unclear():
    np = pytest.importorskip("numpy")
    classes = np.zeros((128, 128), dtype=int)
    classes[24:100, 27:101] = 12
    region = locate_subject(classes)
    views = _scores(candid=.224, ceremony=.223, unclear=.210)
    local = _scores(ceremony=.225, unclear=.215)[0]
    assert select_topics(views, Thresholds()) == ()
    assert regional_topics(views, region, local, Thresholds()) == ("people",)
    local[-1] = .228
    assert regional_topics(views, region, local, Thresholds()) == ()
