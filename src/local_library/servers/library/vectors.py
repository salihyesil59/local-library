"""The library's embedding vectors in memory, so that not every search reads all of them from the database."""

from __future__ import annotations

import sqlite3
from typing import TYPE_CHECKING

from local_library import load_numpy
from local_library.servers.common import normalize

if TYPE_CHECKING:
    import numpy as np

BLOCK = 4096  # vectors per block


class VectorCache:
    """The vectors stay float16 as in the database (90,000 of 2048 dimensions take 370 MB) and only one block at a
    time is converted to float32 for the product. After a change of the database only the new vectors are read, so
    searches stay fast while Library.embed_missing is at work."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._state: tuple[int, int] | None = None  # the database state the cache was last compared with
        self._model: str | None = None  # the model of the vectors
        self._epoch: str | None = None  # see forget
        self._known: dict[int, tuple[int, float]] = {}  # chunk id -> (doc id, its indexed_at); chunk ids are reused
        self._blocks: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []  # chunk ids, doc ids, vectors

    def forget(self) -> None:
        """Make this and every other process read all vectors again, when the same chunks get new ones. The caller
        commits."""
        self.conn.execute(
            """INSERT INTO meta (key, value) VALUES ('vectors_epoch', '1')
               ON CONFLICT(key) DO UPDATE SET value = value + 1"""
        )

    def scores(self, query: np.ndarray, model: str, doc_ids: list[int]) -> dict[int, float]:
        """Cosine similarity of `query` with the chunks of these docs that have a vector, the highest first. Empty
        when the vectors come from another model than `model`."""
        self._refresh()
        if self._model != model or not self._blocks:
            return {}
        np = load_numpy()
        query = normalize(query[None])[0]
        ids, values = [], []
        for chunks, docs, vectors in self._blocks:
            if vectors.shape[1] != query.shape[0]:
                continue
            wanted = np.isin(docs, doc_ids)
            if wanted.any():
                ids.append(chunks[wanted])
                values.append((vectors if wanted.all() else vectors[wanted]).astype(np.float32) @ query)
        if not ids:
            return {}
        all_ids, all_values = np.concatenate(ids), np.concatenate(values)
        order = np.argsort(-all_values)
        return dict(zip(all_ids[order].tolist(), all_values[order].tolist(), strict=True))

    def _refresh(self) -> None:
        # data_version counts the commits of other connections, total_changes the changes of this one
        state = (self.conn.execute("PRAGMA data_version").fetchone()[0], self.conn.total_changes)
        if state == self._state:
            return
        meta = dict(
            tuple(r)
            for r in self.conn.execute("SELECT key, value FROM meta WHERE key IN ('embedding_model', 'vectors_epoch')")
        )
        self._model = meta.get("embedding_model")
        if meta.get("vectors_epoch") != self._epoch:
            self._epoch = meta.get("vectors_epoch")
            self._known, self._blocks = {}, []
        current = {
            r[0]: (r[1], r[2])
            for r in self.conn.execute(
                """SELECT c.id, c.doc_id, d.indexed_at FROM chunks c JOIN docs d ON d.id = c.doc_id
                   WHERE c.embedding IS NOT NULL"""
            )
        }
        self._drop([i for i, key in self._known.items() if current.get(i) != key])
        new = [i for i in current if i not in self._known]
        for start in range(0, len(new), BLOCK):
            self._read(new[start : start + BLOCK])
        self._state = state

    def _drop(self, gone: list[int]) -> None:
        if not gone:
            return
        np = load_numpy()
        for i in gone:
            del self._known[i]
        blocks = []
        for block in self._blocks:
            kept = ~np.isin(block[0], gone)
            if kept.any():
                blocks.append(block if kept.all() else tuple(a[kept] for a in block))
        self._blocks = blocks

    def _read(self, chunk_ids: list[int]) -> None:
        np = load_numpy()
        rows = self.conn.execute(
            f"""SELECT c.id, c.doc_id, d.indexed_at, c.embedding FROM chunks c JOIN docs d ON d.id = c.doc_id
                WHERE c.embedding IS NOT NULL AND c.id IN ({",".join("?" * len(chunk_ids))})""",
            chunk_ids,
        ).fetchall()
        if not rows:
            return
        block = (
            np.array([r[0] for r in rows], dtype=np.int64),
            np.array([r[1] for r in rows], dtype=np.int64),
            np.frombuffer(b"".join(r[3] for r in rows), dtype=np.float16).reshape(len(rows), -1),
        )
        self._known.update((r[0], (r[1], r[2])) for r in rows)
        last = self._blocks[-1] if self._blocks else None
        if last and len(last[0]) + len(rows) <= BLOCK and last[2].shape[1] == block[2].shape[1]:
            self._blocks[-1] = tuple(np.concatenate(pair) for pair in zip(last, block, strict=True))
        else:
            self._blocks.append(block)
