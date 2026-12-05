"""从照片库的 EXIF 拍摄时间识别适合在浏览视图折叠的延时序列。"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, replace
from datetime import datetime
from itertools import accumulate, groupby, pairwise
from math import ceil, floor, gcd, isfinite
from pathlib import Path
from statistics import median
from typing import NamedTuple

from src.photo_info import EXIF_ERROR, PhotoInfo
from src.scanner import CATEGORY_JPEG, CATEGORY_NEF

_MIN_FRAMES = 11  # 10 帧及以下始终逐张显示。
_MIN_SPAN_SECONDS = 30
_FAST_MIN_SPAN_SECONDS = 60
_CADENCE_SAMPLE = 8
_MIN_GAPS_BETWEEN_DROPS = 5
_FRAME_NAME = re.compile(r"(.*?)([0-9]{1,12})$")

Camera = tuple[str, str]


class _Segment(NamedTuple):
    first: int
    last: int  # 含末帧。
    cadence: float


@dataclass(frozen=True)
class TimelapseFrame:
    taken_at: datetime
    members: tuple[PhotoInfo, ...]


@dataclass(frozen=True)
class TimelapseStack:
    id: str
    frames: tuple[TimelapseFrame, ...]
    cover: PhotoInfo
    cadence_seconds: float

    @property
    def frame_count(self) -> int:
        return len(self.frames)

    @property
    def members(self) -> tuple[PhotoInfo, ...]:
        return tuple(photo for frame in self.frames for photo in frame.members)

    def only_raw(self) -> TimelapseStack | None:
        """保留原序列的标识和节奏，用可见的 RAW 帧生成叠卡。"""
        frames = []
        for frame in self.frames:
            members = tuple(photo for photo in frame.members if photo.category == CATEGORY_NEF)
            if members:
                frames.append(TimelapseFrame(frame.taken_at, members))
        if not frames:
            return None
        cover = frames[len(frames) // 2].members[0]
        return replace(self, frames=tuple(frames), cover=cover)


@dataclass(frozen=True)
class _Capture:
    photo: PhotoInfo
    taken_at: datetime | None
    camera: Camera


def detect_timelapse(photos: Iterable[PhotoInfo]) -> tuple[TimelapseStack, ...]:
    """按目录和相机时间线检测稳定的长序列，只读取照片库记录。"""
    by_name: dict[Path, list[_Capture]] = defaultdict(list)
    for photo in photos:
        if photo.category not in (CATEGORY_NEF, CATEGORY_JPEG):
            continue
        camera = (
            (photo.camera_make or "").strip().casefold(),
            (photo.camera_model or "").strip().casefold(),
        )
        by_name[photo.path.with_suffix("")].append(_Capture(photo, _capture_time(photo), camera))

    timelines: dict[tuple[Path, Camera], list[TimelapseFrame]] = defaultdict(list)
    for name, captures in by_name.items():
        for camera, frame in _frames_for_name(captures):
            timelines[name.parent, camera].append(frame)

    stacks = [stack for timeline in timelines.values() for stack in _detect_timeline(timeline)]
    return tuple(sorted(stacks, key=lambda stack: (stack.frames[0].taken_at, stack.id)))


def _capture_time(photo: PhotoInfo) -> datetime | None:
    if not photo.taken_at or len(photo.taken_at) != 19:
        return None
    try:
        taken_at = datetime.fromisoformat(photo.taken_at)
    except ValueError:
        return None
    return taken_at if taken_at.tzinfo is None and taken_at.microsecond == 0 else None


def _frames_for_name(captures: list[_Capture]) -> Iterator[tuple[Camera, TimelapseFrame]]:
    if len(captures) == 2:
        raw, jpeg = sorted(captures, key=lambda item: item.photo.category != CATEGORY_NEF)
        if raw.photo.category == CATEGORY_NEF and jpeg.photo.category == CATEGORY_JPEG:
            matching_camera = all(not a or not b or a == b for a, b in zip(raw.camera, jpeg.camera))
            matching_time = not raw.taken_at or not jpeg.taken_at or raw.taken_at == jpeg.taken_at
            taken_at = raw.taken_at or jpeg.taken_at
            if taken_at and matching_camera and matching_time:
                make = raw.camera[0] or jpeg.camera[0]
                model = raw.camera[1] or jpeg.camera[1]
                yield (make, model), TimelapseFrame(taken_at, (raw.photo, jpeg.photo))
                return

    for capture in captures:
        if capture.taken_at is not None:
            yield capture.camera, TimelapseFrame(capture.taken_at, (capture.photo,))


def _detect_timeline(frames: list[TimelapseFrame]) -> Iterator[TimelapseStack]:
    frames.sort(key=lambda frame: frame.taken_at)
    clear_frames: list[TimelapseFrame] = []
    for _, same_time in groupby(frames, key=lambda frame: frame.taken_at):
        simultaneous = tuple(same_time)
        if len(simultaneous) == 1:
            clear_frames.append(simultaneous[0])
        else:
            # 相机相同且记录到同一秒的多个独立帧，可能来自交错相机或高速连拍。
            yield from _regular_runs(clear_frames)
            clear_frames = []
    yield from _regular_runs(clear_frames)


def _regular_runs(frames: list[TimelapseFrame]) -> Iterator[TimelapseStack]:
    if len(frames) < _MIN_FRAMES:
        return
    gaps = [(right.taken_at - left.taken_at).total_seconds() for left, right in pairwise(frames)]
    segments = _stable_segments(frames, gaps)
    previous = next(segments, None)
    if previous is None:
        return
    stack_start, stack_cadence = previous.first, previous.cadence
    for segment in segments:
        if _continuous_exposure(frames, gaps, previous, segment):
            # 合并后用实际帧间隔的中位数展示节奏，最后一段仍独立用于复核下一切点。
            stack_cadence = None
        else:
            yield _make_stack(frames[stack_start : previous.last + 1], stack_cadence)
            stack_start, stack_cadence = segment.first, segment.cadence
        previous = segment
    yield _make_stack(frames[stack_start : previous.last + 1], stack_cadence)


def _make_stack(frames: list[TimelapseFrame], cadence: float | None) -> TimelapseStack:
    middle = frames[len(frames) // 2]
    cover = next(
        (photo for photo in middle.members if photo.category == CATEGORY_JPEG and photo.exif_status != EXIF_ERROR),
        middle.members[0],
    )
    if cadence is None:
        cadence = median((b.taken_at - a.taken_at).total_seconds() for a, b in pairwise(frames))
    return TimelapseStack(f"timelapse:{frames[0].members[0].path}", tuple(frames), cover, cadence)


def _stable_segments(
    frames: list[TimelapseFrame], gaps: list[float],
) -> Iterator[_Segment]:
    start = 0
    while start + _MIN_FRAMES <= len(frames):
        sample = gaps[start : start + _CADENCE_SAMPLE]
        cadence = float(median(sample))
        if not cadence.is_integer():
            # 交替早/晚一秒可让中位数偏半秒，用窗口两端的总时长消除歧义。
            elapsed = sum(sample)
            period = round(elapsed / len(sample))
            if abs(elapsed - len(sample) * period) <= 1 and all(abs(gap - period) <= 1 for gap in sample):
                cadence = float(period)
        steady_gaps = sum(_matches_gap(gap, cadence) for gap in sample)
        if not _matches_gap(sample[0], cadence) or steady_gaps < _CADENCE_SAMPLE - 1:
            start += 1
            continue

        reference_exposure = median(
            _shutter_seconds(frame) or 0
            for frame in frames[start : start + _CADENCE_SAMPLE]
        )
        end = start
        last_drop = start - _MIN_GAPS_BETWEEN_DROPS
        while end < len(gaps):
            gap = gaps[end]
            steady = _matches_gap(gap, cadence) and not _starts_new_cadence(gaps, end, cadence)
            if not steady:
                if _settled_at_new_cadence(gaps, end, cadence):
                    break
                if not _matches_exposure_gap(frames[end], frames[end + 1], gap, cadence, reference_exposure):
                    if not _isolated_drop(gaps, end, cadence, last_drop):
                        break
                    last_drop = end
            end += 1

        span = (frames[end].taken_at - frames[start].taken_at).total_seconds()
        min_span = _FAST_MIN_SPAN_SECONDS if cadence < 2 else _MIN_SPAN_SECONDS
        if end - start + 1 < _MIN_FRAMES or span < min_span:
            start += 1
            continue

        if not _has_conflicting_numbers(frames[start : end + 1]):
            yield _Segment(start, end, cadence)
        start = end + 1


def _shutter_seconds(frame: TimelapseFrame) -> float | None:
    # RAW 缺快门时，同帧 JPEG 的 EXIF 也可提供证据。
    for photo in frame.members:
        shutter = photo.exposure_time_s
        if shutter is not None and shutter > 0 and isfinite(shutter):
            return shutter
    return None


def _exposure_intervals(frames: list[TimelapseFrame], gaps: list[float]) -> list[tuple[float, float]]:
    """用连续编号配对前一帧快门和每帧间隔，无法归属于同一拍摄流时返回空列表。"""
    focal_lengths = {p.focal_length_mm for frame in frames for p in frame.members if p.focal_length_mm}
    if len(focal_lengths) > 1:
        return []
    numbers = [_FRAME_NAME.fullmatch(frame.members[0].path.stem.casefold()) for frame in frames]
    shutters = [_shutter_seconds(frame) for frame in frames]
    samples = []
    last_drop = -_MIN_GAPS_BETWEEN_DROPS
    for i, (before, after) in enumerate(pairwise(numbers)):
        shutter = shutters[i]
        if shutter is None or shutter > gaps[i] + 2:
            return []
        if not before or not after or before[1] != after[1]:
            return []
        step = int(after[2]) - int(before[2])
        # 缺一张时只在两端曝光一致时估算中间帧，实际耗时仍须吻合。
        if step != 1:
            if step != 2 or shutter != shutters[i + 1] or i - last_drop < _MIN_GAPS_BETWEEN_DROPS:
                return []
            last_drop = i
        samples.append((shutter, gaps[i] / step))
    return samples


def _continuous_exposure(
    frames: list[TimelapseFrame], gaps: list[float], left: _Segment, right: _Segment,
) -> bool:
    """只在切点两侧分别支持同一计时方式、且跨界的每个间隔都吻合时合并。"""
    if left.cadence == right.cadence:
        return False
    lo = max(left.first, left.last - 2 * _CADENCE_SAMPLE)
    hi = min(right.last, right.first + 2 * _CADENCE_SAMPLE)
    samples = _exposure_intervals(frames[lo : hi + 1], gaps[lo:hi])
    if not samples:
        return False
    bridge_start, bridge_end = left.last - lo, right.first - lo
    earlier, later = samples[:bridge_start], samples[bridge_end:]
    if median(shutter for shutter, _ in earlier) == median(shutter for shutter, _ in later):
        return False

    # 分别验证两侧，避免较长的一侧淹没另一侧的持续偏差。
    def fits(errors: list[float]) -> bool:
        left_errors, right_errors = errors[:bridge_start], errors[bridge_end:]
        left_bias, right_bias = median(left_errors), median(right_errors)
        return (
            max(errors) <= 2  # 一处长停顿也不能当作普通离群点。
            and all(abs(error) <= 1 for error in errors[bridge_start:bridge_end])
            and all(sum(abs(error) > 1 for error in side) <= 1 for side in (left_errors, right_errors))
            and max(abs(left_bias), abs(right_bias), abs(left_bias - right_bias)) <= 0.5
        )

    wait = median(gap - shutter for shutter, gap in earlier + later)
    if wait >= 0 and fits([gap - shutter - wait for shutter, gap in samples]):
        return True

    # 相邻两种实测节奏可以都跳了拍（如 9 和 6 秒）。中位数可落在半秒。
    tick = gcd(round(2 * left.cadence), round(2 * right.cadence)) / 2
    for strictly_after in (True, False):
        errors = []
        caught_last_tick = False
        for i, (shutter, gap) in enumerate(samples):
            beats = floor(shutter / tick) + 1 if strictly_after else ceil(shutter / tick)
            error = gap - beats * tick
            # 曝光恰好占满一个或多个节拍，交界处偶尔赶得上最后一拍。
            at_cut = bridge_start <= i < bridge_end
            on_tick = shutter == (beats - 1) * tick
            if (at_cut and strictly_after and on_tick and not caught_last_tick
                    and error < -1 and abs(gap - shutter) <= 1):
                error = gap - shutter
                caught_last_tick = True
            errors.append(error)
        if fits(errors):
            return True
    return False


def _matches_gap(gap: float, cadence: float) -> bool:
    rounding_tolerance = 0.75 if cadence < 3 else 1.0
    return abs(gap - cadence) <= max(rounding_tolerance, cadence * 0.10)


def _matches_exposure_gap(
    left: TimelapseFrame, right: TimelapseFrame, gap: float, cadence: float, reference_exposure: float,
) -> bool:
    previous, following = left.members[0], right.members[0]
    shutter, next_shutter = _shutter_seconds(left), _shutter_seconds(right)
    if shutter is None or next_shutter is None or shutter > gap + 1:
        return False
    if previous.focal_length_mm != following.focal_length_mm:
        return False

    shortest, longest = sorted((shutter, next_shutter))
    # Exposure near the interval can delay the next capture. During an exposure
    # ramp, the gap can also track the changed shutter time plus the same wait.
    delayed = shutter >= max(1, cadence - 0.5) and cadence < gap <= cadence + min(shutter, cadence) + 1
    wait = cadence - reference_exposure
    ramped = (
        4 <= reference_exposure <= cadence + 1
        and shortest >= 1
        and max(abs(shortest - reference_exposure), abs(longest - reference_exposure)) >= 1
        and max(shutter - 1, shortest + wait - 2) <= gap <= shutter + wait + 2
    )
    if not (delayed or ramped):
        return False

    before = _FRAME_NAME.fullmatch(previous.path.stem.casefold())
    after = _FRAME_NAME.fullmatch(following.path.stem.casefold())
    return bool(before and after and before[1] == after[1] and int(after[2]) == int(before[2]) + 1)


def _starts_new_cadence(gaps: list[float], position: int, cadence: float) -> bool:
    difference = gaps[position] - cadence
    if abs(difference) < 1.0:
        return False
    sample = gaps[position : position + _CADENCE_SAMPLE]
    if len(sample) < _CADENCE_SAMPLE:
        return False
    direction = 1 if difference > 0 else -1
    return all((gap - cadence) * direction >= 1.0 for gap in sample)


def _settled_at_new_cadence(gaps: list[float], position: int, cadence: float) -> bool:
    # 孤立的延迟可以由单帧快门解释。若后面已形成新的稳定片段，需复核整个切点。
    sample = gaps[position + 1 : position + _MIN_FRAMES]
    if len(sample) < _MIN_FRAMES - 1:
        return False
    upcoming = median(sample)
    period = sum(sample) / len(sample)
    return (
        abs(upcoming - cadence) >= 1
        and (_matches_gap(gaps[position], upcoming) or not _matches_gap(gaps[position], cadence))
        # 秒级时间戳可使小数周期交替取整。整段的拍摄时刻仍应贴近同一条时间线。
        and all(abs(elapsed - i * period) <= 1 for i, elapsed in enumerate(accumulate(sample), 1))
    )


def _isolated_drop(gaps: list[float], position: int, cadence: float, last_drop: int) -> bool:
    return (
        position - last_drop >= _MIN_GAPS_BETWEEN_DROPS
        and position + 2 < len(gaps)
        and _matches_gap(gaps[position], cadence * 2)
        and _matches_gap(gaps[position + 1], cadence)
        and _matches_gap(gaps[position + 2], cadence)
    )


def _has_conflicting_numbers(run: list[TimelapseFrame]) -> bool:
    previous: tuple[str, int] | None = None
    transitions = 0
    conflicts = 0
    for frame in run:
        match = _FRAME_NAME.fullmatch(frame.members[0].path.stem.casefold())
        if not match:
            previous = None
            continue
        prefix, number = match[1], int(match[2])
        if previous is not None:
            transitions += 1
            if previous[0] != prefix or previous[1] >= number:
                conflicts += 1
        previous = prefix, number
    # 多次编号倒退或前缀交错，比一次文件名计数器回绕更像混合了多个拍摄流。
    return conflicts >= 3 and conflicts * 5 >= transitions
