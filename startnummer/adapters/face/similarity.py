"""Compare all faces of an album once, so similarity thresholds can change quickly.

Uses NumPy when the device extra installed it. Holds similarities in memory only.
"""

from collections.abc import Sequence

from startnummer.core.identity import FaceItem, SimilarPair, cosine_similarity
from startnummer.core.types import Embedding

_BLOCK = 1024


class FacePairs:
    """Every pair of faces from different photos that is at least `floor` alike."""

    def __init__(self, faces: Sequence[tuple[int, Embedding]], floor: float) -> None:
        self._row = {id(embedding): row for row, (_, embedding) in enumerate(faces)}
        # Keep the embeddings alive: rows are looked up by object identity.
        self._faces = faces
        self._pairs = sorted(_similar(faces, floor), reverse=True)

    def forget_embeddings(self) -> list[Embedding]:
        """Replace the embeddings by placeholders, one per face, that find the same pairs."""
        placeholders = [[float(row)] for row in range(len(self._faces))]
        self._row = {id(placeholder): row for row, placeholder in enumerate(placeholders)}
        self._faces = [(photo, placeholders[row]) for row, (photo, _) in enumerate(self._faces)]
        return placeholders

    def __call__(self, items: Sequence[FaceItem], min_similarity: float) -> list[SimilarPair]:
        owner = {self._row[id(embedding)]: i for i, item in enumerate(items) for embedding in item.embeddings}
        found = []
        for similarity, a, b in self._pairs:
            if similarity < min_similarity:
                break
            i, j = owner.get(a), owner.get(b)
            if i is not None and j is not None:
                found.append((similarity, min(i, j), max(i, j)))
        return found


def _similar(faces, floor):
    try:
        import numpy as np
    except ImportError:
        return [
            (similarity, a, b)
            for a, (photo, embedding) in enumerate(faces)
            for b in range(a + 1, len(faces))
            if faces[b][0] != photo and (similarity := cosine_similarity(embedding, faces[b][1])) >= floor
        ]
    if not faces:
        return []
    photos = np.array([photo for photo, _ in faces])
    vectors = np.array([embedding for _, embedding in faces], dtype=np.float64)
    vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)
    pairs = []
    for start in range(0, len(vectors), _BLOCK):
        block = vectors[start : start + _BLOCK] @ vectors[start:].T
        rows, columns = np.nonzero(block >= floor)
        later = (columns > rows) & (photos[rows + start] != photos[columns + start])
        rows, columns = rows[later], columns[later]
        pairs.extend(
            zip(block[rows, columns].tolist(), (rows + start).tolist(), (columns + start).tolist(), strict=True)
        )
    return pairs
