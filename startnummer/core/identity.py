"""Cluster subjects by face similarity for within-album bib propagation.

Uses cosine similarity and greedy single-link merging, and keeps people apart who
cannot be the same. Embeddings use plain Python sequences to keep NumPy out of core.
"""

import math
from collections.abc import Callable, Hashable, Mapping, Sequence
from typing import NamedTuple

from startnummer.core.analysis_setup import DEFAULT_THRESHOLDS
from startnummer.core.types import Embedding


class FaceItem(NamedTuple):
    key: Hashable  # caller-defined identity, e.g. (record_index, subject_index)
    photo: Hashable
    embeddings: Sequence[Embedding]  # one subject may carry several face reads


SimilarPair = tuple[float, int, int]  # similarity and the positions of two items
PairFinder = Callable[[Sequence[FaceItem], float], list[SimilarPair]]


def cosine_similarity(a: Embedding, b: Embedding) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


def _best_similarity(a: FaceItem, b: FaceItem) -> float:
    # Single-link at subject level: the closest embedding pair decides.
    return max(
        (cosine_similarity(ea, eb) for ea in a.embeddings for eb in b.embeddings),
        default=0.0,
    )


def similar_pairs(items: Sequence[FaceItem], min_similarity: float) -> list[SimilarPair]:
    return [
        (similarity, i, j)
        for i in range(len(items))
        for j in range(i + 1, len(items))
        if (similarity := _best_similarity(items[i], items[j])) >= min_similarity
    ]


def cluster_faces(
    items: Sequence[FaceItem],
    *,
    min_similarity: float = DEFAULT_THRESHOLDS.face_similarity,
    numbers: Mapping[Hashable, str] | None = None,
    exclude: Callable[[str, str], bool] = str.__ne__,
    pairs: PairFinder = similar_pairs,
) -> list[list[Hashable]]:
    """Groups items by face similarity; singletons included.

    Two people in the same photo are never grouped, nor are items whose numbers exclude
    each other. Greedy merge by descending similarity, so when a face is similar to two
    mutually-exclusive identities it joins the closer.
    """
    numbers = numbers or {}
    parent = list(range(len(items)))
    photos = [{item.photo} for item in items]
    worn = [{numbers[item.key]} if item.key in numbers else set() for item in items]

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    for _, i, j in sorted(pairs(items, min_similarity), reverse=True):
        ri, rj = find(i), find(j)
        if ri == rj or not photos[ri].isdisjoint(photos[rj]):
            continue
        if any(exclude(a, b) for a in worn[ri] for b in worn[rj]):
            continue
        parent[rj] = ri
        photos[ri] |= photos[rj]
        worn[ri] |= worn[rj]

    groups: dict[int, list[Hashable]] = {}
    for i, item in enumerate(items):
        groups.setdefault(find(i), []).append(item.key)
    return list(groups.values())
