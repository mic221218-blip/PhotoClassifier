from dataclasses import replace
from datetime import datetime, timedelta
from itertools import accumulate, pairwise
from pathlib import Path

import pytest

from src.photo_info import PhotoInfo
from src.timelapse import detect_timelapse


START = datetime(2026, 11, 18, 6, 10)


def _shoot(
    count: int, *,
    interval: int = 5,
    start: datetime = START,
    folder: str = "shoot",
    camera: str = "Z6III",
    prefix: str = "DSC_",
    first_number: int = 0,
) -> list[PhotoInfo]:
    return [
        PhotoInfo(
            path=Path(folder) / f"{prefix}{first_number + index:04}.NEF",
            category="nef",
            size_bytes=1024,
            taken_at=(start + timedelta(seconds=interval * index)).isoformat(sep=" "),
            camera_make="Nikon",
            camera_model=camera,
        )
        for index in range(count)
    ]


def _timed_photos(shutters, gaps, *, start=START, first_number=0):
    photos = _shoot(len(shutters), first_number=first_number)
    return [
        replace(photo, taken_at=(start + timedelta(seconds=elapsed)).isoformat(sep=" "),
                exposure_time_s=shutter, focal_length_mm=83)
        for photo, elapsed, shutter in zip(photos, accumulate(gaps, initial=0), shutters, strict=True)
    ]


@pytest.mark.parametrize("interval", [5, 30, 60])
def test_long_sequence_becomes_one_ordered_stack(interval):
    photos = _shoot(1000, interval=interval)

    (stack,) = detect_timelapse(reversed(photos))

    assert stack.frame_count == 1000
    assert stack.members == tuple(photos)
    assert stack.cover == photos[500]
    assert stack.cadence_seconds == interval
    assert stack.id == detect_timelapse(photos)[0].id


def test_short_burst_and_missing_exif_are_not_stacked():
    original = _shoot(100, interval=1)
    burst = original[:10]
    missing_exif = [
        replace(photo, taken_at=None, modified_at=photo.taken_at)
        for photo in original[10:]
    ]

    assert detect_timelapse(burst + missing_exif) == ()
    assert detect_timelapse(original[:50]) == ()  # 只有 49 秒


@pytest.mark.parametrize("frame_count", [11, 15])
def test_short_regular_timelapse_is_independent_of_smaller_batches(frame_count):
    sequence = _shoot(frame_count, interval=3)
    small_batch = _shoot(10, start=START + timedelta(minutes=5), first_number=frame_count)

    (stack,) = detect_timelapse(sequence + small_batch)

    assert stack.members == tuple(sequence)


def test_same_name_raw_and_jpeg_are_one_frame_and_both_kept():
    photos = _shoot(60)
    jpegs = [
        replace(raw, path=raw.path.with_suffix(".JPG"), category="jpeg", taken_at=None)
        for raw in photos
    ]

    (stack,) = detect_timelapse([*photos, *jpegs])

    assert stack.frame_count == 60
    assert len(stack.members) == 120
    assert stack.frames[0].members == (photos[0], jpegs[0])
    assert stack.cover == jpegs[30]
    assert detect_timelapse([*photos[:10], *jpegs[:10]]) == ()


def test_dropped_frame_and_small_jitter_do_not_split_the_sequence():
    photos = _shoot(100)
    for index in (3, 7, 30, 64):
        original = datetime.fromisoformat(photos[index].taken_at)
        photos[index] = replace(photos[index], taken_at=(original + timedelta(seconds=1)).isoformat(sep=" "))
    del photos[50]

    (stack,) = detect_timelapse(photos)

    assert stack.members == tuple(photos)
    assert stack.cadence_seconds == 5


@pytest.mark.parametrize(("gaps", "shutters"), [
    ([3, 2, 4] * 14 + [5, 4, 6, 5, 6, 7, 5, 6, 6, 6] + [3] * 14, [3] * 67),
    ([33] * 7 + [31, 30, 26, 27, 24, 25], [30] * 8 + [25] * 4 + [20] * 2),
])
def test_exposure_changes_do_not_drop_or_split_timelapse_frames(gaps, shutters):
    photos = _timed_photos(shutters, gaps)
    (stack,) = detect_timelapse(photos)

    assert stack.members == tuple(photos)


def test_jinji_lake_sunrise_preserves_the_whole_paired_sequence_and_its_boundaries():
    # 图库中 4945–5063 的快门与秒级时间戳。偏移按帧记录，正好保留切点处的早/晚一拍。
    shutters = [6] * 12 + [5] * 9 + [4] * 13 + [3] * 13 + [2.5] * 19 + [2] * 28 + [1.6] * 25
    times = list(accumulate([9] * 11 + [6] * 35 + [3] * 72, initial=0))
    for i in (1, 17, 19, 38, 47, 48, 52, 58, 75, 108):
        times[i] += 1
    raw = _timed_photos(shutters, [b - a for a, b in pairwise(times)], first_number=4945)
    jpeg = [replace(p, path=p.path.with_suffix(".JPG"), category="jpeg") for p in raw]
    earlier = _shoot(14, interval=33, first_number=4926, start=START - timedelta(seconds=174 + 13 * 33))
    singles = _timed_photos([13, 13, 13, 10], [16, 20, 16],
                            first_number=4940, start=START - timedelta(seconds=98))
    singles = [replace(p, focal_length_mm=110) for p in singles]
    later = _shoot(15, first_number=5064, start=START + timedelta(seconds=times[-1] + 81))

    before, sunrise, after = detect_timelapse(earlier + singles + raw + jpeg + later)

    assert before.members == tuple(earlier)
    assert after.members == tuple(later)
    assert sunrise.frame_count == 119
    assert sunrise.members == tuple(p for pair in zip(raw, jpeg) for p in pair)
    assert sunrise.only_raw().members == tuple(raw)
    assert sunrise.cover == jpeg[59]


@pytest.mark.parametrize(("shutters", "intervals"), [
    ((1, 6, 14.5), (3, 9, 15)),    # 固定 3 秒节拍，长曝光占去多个节拍。
    ((0.5, 4.5, 11.5), (4, 8, 15)),  # 曝光结束后始终等 3.5 秒。
    ((11.5, 4.5, 0.5), (15, 8, 4)),
])
def test_exposure_ramps_with_a_dropped_frame_and_rounding(shutters, intervals):
    photos = _timed_photos([s for s in shutters for _ in range(20)],
                           [gap for gap in intervals for _ in range(20)][:-1])
    for index in (12, 24, 45):
        timestamp = datetime.fromisoformat(photos[index].taken_at) + timedelta(seconds=1)
        photos[index] = replace(photos[index], taken_at=timestamp.isoformat(sep=" "))
    del photos[27]
    (stack,) = detect_timelapse(photos)
    assert stack.members == tuple(photos)


def test_tick_inference_uses_elapsed_time_when_rounding_skews_the_seed_median():
    shutters = [6] * 20 + [5] * 20
    # 前八个间隔的中位数是 9.5 秒，总时长 73 秒与 8 个 9 秒周期吻合。
    gaps = [10, 8, 10, 8, 9, 10, 8, 10] + [9] * 12 + [6] * 19
    photos = _timed_photos(shutters, gaps)
    (stack,) = detect_timelapse(photos)
    assert stack.members == tuple(photos)


def test_gradual_exposure_ramp_with_jpeg_as_the_shutter_source():
    shutters = [1] * 16 + list(range(2, 20)) + [20] * 16
    jpeg = [replace(p, path=p.path.with_suffix(".JPG"), category="jpeg")
            for p in _timed_photos(shutters, [s + 3 for s in shutters[:-1]])]
    raw = [replace(p, path=p.path.with_suffix(".NEF"), category="nef", exposure_time_s=None)
           for p in jpeg]
    (stack,) = detect_timelapse(jpeg + raw)
    assert stack.members == tuple(p for pair in zip(raw, jpeg) for p in pair)


@pytest.mark.parametrize(("first_gap", "next_gap", "bridge", "first_shutter", "next_shutter"), [
    (5, 10, 10, 5, 5),        # 快门不变，仅靠整数倍不足以解释持续改速。
    (5, 6, 6, 5, 5),          # 1 秒时间精度也不能吞掉整段的 1 秒偏差。
    (5, 7, 7, 1, 1.25),       # 有曝光变化，但幅度解释不了间隔差。
    (5, 11, 11, 2, 8),        # 后一帧的长曝光不能解释在它开始之前的停顿。
    (3, 9, 18, 1, 7),         # 两侧符合相同节拍；跨界的整倍数长间隔仍是断点。
    (5, 8, 11, 5, 8),         # 单帧延迟的旧容差会吞入重启首帧，随后掩盖真正的停顿。
    (3, 6, 6, None, None),    # 时间与编号吻合，缺少快门证据。
])
def test_unexplained_cut_keeps_both_stable_segments(first_gap, next_gap, bridge, first_shutter, next_shutter):
    photos = _timed_photos([first_shutter] * 20 + [next_shutter] * 20,
                           [first_gap] * 19 + [bridge] + [next_gap] * 19)
    assert [s.members for s in detect_timelapse(photos)] == [tuple(photos[:20]), tuple(photos[20:])]


def test_fractional_new_cadence_with_unchanged_exposure_stays_separate():
    photos = _timed_photos([5] * 60, [5] * 19 + [7, 7, 8, 7] * 10)
    assert [s.members for s in detect_timelapse(photos)] == [tuple(photos[:20]), tuple(photos[20:])]


@pytest.mark.parametrize("discontinuity", ["numbers", "focal_length"])
def test_matching_exposure_model_requires_continuity_at_the_cut(discontinuity):
    photos = _timed_photos([1] * 19 + [7] * 21, [3] * 19 + [9] * 20)
    for i in range(20, len(photos)):
        p = photos[i]
        if discontinuity == "numbers":
            photos[i] = replace(p, path=p.path.with_name(f"DSC_{i + 1000}.NEF"))
        else:
            photos[i] = replace(p, focal_length_mm=110)
    assert [s.members for s in detect_timelapse(photos)] == [tuple(photos[:20]), tuple(photos[20:])]


@pytest.mark.parametrize(("new_interval", "transition_gap"), [(30, 30), (6, 6), (5, 45)])
def test_sustained_cadence_change_or_pause_starts_a_new_stack(new_interval, transition_gap):
    first = _shoot(50)
    restart = datetime.fromisoformat(first[-1].taken_at) + timedelta(seconds=transition_gap)
    second = _shoot(50, start=restart, interval=new_interval, first_number=50)

    stacks = detect_timelapse(first + second)

    assert [stack.cadence_seconds for stack in stacks] == [5, new_interval]
    assert [stack.members for stack in stacks] == [tuple(first), tuple(second)]


def test_folder_and_camera_separate_simultaneous_sequences():
    first = _shoot(60, folder="first")
    other_folder = _shoot(60, folder="second")
    other_camera = _shoot(60, folder="first", camera="Z9", prefix="Z9_")

    stacks = detect_timelapse(first + other_folder + other_camera)

    assert {stack.members for stack in stacks} == {tuple(first), tuple(other_folder), tuple(other_camera)}


@pytest.mark.parametrize("offset", [0, 5])
def test_ambiguous_same_model_sequences_stay_individual(offset):
    first = _shoot(60, interval=10)
    other_body = _shoot(60, interval=10, first_number=1200, start=START + timedelta(seconds=offset))

    assert detect_timelapse(first + other_body) == ()


def test_unrelated_burst_is_left_out_of_an_adjacent_sequence():
    burst = _shoot(8, interval=0)
    sequence = _shoot(100, start=START + timedelta(seconds=6), first_number=8)

    (stack,) = detect_timelapse(burst + sequence)

    assert stack.members == tuple(sequence)
