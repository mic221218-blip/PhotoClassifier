"""Folder-independent topic selection and similarity grouping."""
from __future__ import annotations

from dataclasses import dataclass

from src.clip_encoder import ClipEncoder
from src.subject_vocabulary import CO_SUBJECTS, DETAILS, FAMILIES, UNCLEAR


@dataclass(frozen=True)
class Thresholds:
    fine_min: float = 0.248
    fine_gap: float = 0.010
    fine_view_slack: float = 0.018
    broad_min: float = 0.233
    broad_gap: float = 0.007
    unclear_gap: float = 0.016
    consensus_min: float = 0.240
    consensus_gap: float = 0.014
    consensus_unclear_gap: float = 0.010
    dual_gap: float = 0.011
    dual_view_gap: float = 0.009
    similar_min: float = 0.900
    cover_max_similarity: float = 0.960


TOPICS = {key: topic for topics in DETAILS.values() for key, topic in topics.items()}
FAMILY_OF = {key: family for family, topics in DETAILS.items() for key in topics}
FINE_KEYS = tuple(TOPICS)
BROAD_KEYS = tuple(FAMILIES)
ALL_CAPTIONS = (*TOPICS.values(), *FAMILIES.values(), UNCLEAR)
FAMILY_COLUMNS = {family: [FINE_KEYS.index(key) for key in topics] for family, topics in DETAILS.items()}


class OverviewEncoder:
    def __init__(self, models):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        self.clip = ClipEncoder(models, options)
        self.np = self.clip.np
        vectors = self.clip.text_vectors(prompt for topic in ALL_CAPTIONS for prompt in topic.prompts)
        means = vectors.reshape(len(ALL_CAPTIONS), 2, -1).mean(axis=1)
        norms = self.np.linalg.norm(means, axis=1, keepdims=True)
        if not self.np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("文本特征无效")
        self.text = means / norms

    def image_vectors(self, image):
        width, height = image.size
        dx, dy = width // 8, height // 8
        center = image.crop((dx, dy, width - dx, height - dy))
        return self.np.stack((self.clip.image_vector(image), self.clip.image_vector(center)))


def select_topics(view_scores, thresholds: Thresholds) -> tuple[str, ...]:
    """Require agreement across the full frame and center, or back off to a parent."""
    scores = view_scores.mean(axis=0)
    order = (-scores[:len(FINE_KEYS)]).argsort(kind="stable")
    first, second, third = order[:3]
    unclear = scores[-1]

    def supported(index):
        return (scores[index] >= thresholds.fine_min
                and view_scores[:, index].min() >= thresholds.fine_min - thresholds.fine_view_slack
                and scores[index] - unclear >= thresholds.unclear_gap)

    first_key, second_key = FINE_KEYS[first], FINE_KEYS[second]
    family_pair = frozenset((FAMILY_OF[first_key], FAMILY_OF[second_key]))
    separation = view_scores[:, first] - view_scores[:, second]
    gap = scores[first] - scores[second]
    if supported(first):
        if (gap <= thresholds.dual_gap and family_pair in CO_SUBJECTS and supported(second)
                and scores[second] - scores[third] >= thresholds.fine_gap
                and separation.min() <= -thresholds.dual_view_gap
                and separation.max() >= thresholds.dual_view_gap):
            return first_key, second_key
        if gap >= thresholds.fine_gap and separation.min() >= -thresholds.dual_view_gap:
            return (first_key,)

    # Let concrete evidence vote for its family along with the broad caption.
    family_scores = {key: 0.40 * scores[len(FINE_KEYS) + i] + 0.60 * scores[FAMILY_COLUMNS[key]].max()
                     for i, key in enumerate(BROAD_KEYS)}
    first_family, second_family = sorted(family_scores, key=family_scores.get, reverse=True)[:2]
    best_family_score = family_scores[first_family]
    if (best_family_score >= thresholds.broad_min
            and best_family_score - family_scores[second_family] >= thresholds.broad_gap
            and best_family_score - unclear >= thresholds.unclear_gap):
        return (first_family,)

    # Several plausible variants can agree on the family when its generic
    # caption is weak. Still compare against the strongest outside concept.
    if len(family_pair) == 1:
        family = FAMILY_OF[first_key]
        outside = next(scores[index] for index in order if index not in FAMILY_COLUMNS[family])
        if (scores[first] >= thresholds.consensus_min
                and scores[first] - outside >= thresholds.consensus_gap
                and scores[first] - unclear >= thresholds.consensus_unclear_gap):
            return (family,)
    return ()


def similarity_groups(vectors, unknown, minimum):
    """Build deterministic groups whose every pair clears the cosine threshold."""
    buckets: list[list[int]] = []
    if not unknown:
        return []
    candidates = vectors[unknown]
    for start in range(0, len(candidates), 128):
        scores = candidates[start:start + 128] @ candidates[:start + 128].T
        for position, row in enumerate(scores, start):
            best = None
            best_link = minimum
            for group in buckets:
                link = float(row[group].min())
                if link >= best_link:
                    best, best_link = group, link
            if best is None:
                buckets.append([position])
            else:
                best.append(position)
    return [[unknown[index] for index in group] for group in buckets if len(group) > 1]


def choose_covers(vectors, members, maximum, *, strength=None):
    """Pick a central or strongly named frame, then add distinct views."""
    selected = []
    candidates = vectors[members]
    centrality = candidates @ candidates.mean(axis=0)
    ranking = centrality if strength is None else strength
    for index in (-ranking).argsort(kind="stable"):
        if not selected or (candidates[selected] @ candidates[index]).max() < maximum:
            selected.append(index)
            if len(selected) == 3:
                break
    return [members[index] for index in selected]
