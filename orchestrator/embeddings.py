"""Local Polish text embeddings (1024-dim) for hybrid pgvector + FTS search in memory_l3/l2.

Supports:
- `OnnxE5Embedder`: `intfloat/multilingual-e5-large` INT8 ONNX on CPU (native 1024-dim, strong Polish
  semantic synonym matching, e.g. samochód <-> auto, lekarz <-> doktor, przegląd <-> serwis).
- `HashingPolishEmbedder`: zero-dependency 1024-dim char/word n-gram projection with Polish diacritic
  folding and prefix stemming (handles Polish inflections like dentysta/dentysty/dentyście in < 0.2 ms;
  automatic fallback when ONNX runtime or model files are unavailable).
"""

from __future__ import annotations

import hashlib
import logging
import math
import os
import re
from pathlib import Path
from typing import Protocol, Sequence

EMBEDDING_DIM = 1024

log = logging.getLogger("alfred.embeddings")

_PL_TRANS = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzacelnoszz")
_WORD_RE = re.compile(r"[a-z0-9]{2,}")

DEFAULT_EMBEDDER_DIRS = (
    "/models/embeddings/multilingual-e5-large",
    "/srv/models/embeddings/multilingual-e5-large",
)


def format_pgvector(vec: Sequence[float]) -> str:
    """Format a float vector as a PostgreSQL pgvector literal `[0.123456,...]`."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


class Embedder(Protocol):
    dim: int

    def embed_query(self, text: str) -> list[float]: ...

    def embed_passage(self, text: str) -> list[float]: ...


class HashingPolishEmbedder:
    """Fast, deterministic 1024-dim L2-normalized Polish embedder (char n-grams + word stems)."""

    dim = EMBEDDING_DIM

    def _features(self, text: str) -> list[tuple[str, float]]:
        norm = (text or "").lower().translate(_PL_TRANS)
        words = _WORD_RE.findall(norm)
        feats: list[tuple[str, float]] = []
        for w in words:
            feats.append((f"w:{w}", 2.0))
            if len(w) >= 5:
                feats.append((f"s:{w[:5]}", 2.5))
            if len(w) >= 4:
                feats.append((f"s4:{w[:4]}", 1.5))
            padded = f"^{w}$"
            for n in (3, 4):
                for i in range(max(0, len(padded) - n + 1)):
                    feats.append((f"c{n}:{padded[i : i + n]}", 1.0))
        return feats

    def _embed(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feat, weight in self._features(text):
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign * weight
        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0.0:
            vec = [v / norm for v in vec]
        return vec

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)

    def embed_passage(self, text: str) -> list[float]:
        return self._embed(text)


class OnnxE5Embedder:
    """Local `multilingual-e5-large` INT8 ONNX embedder on CPU (native 1024-dim, high Polish accuracy)."""

    dim = EMBEDDING_DIM

    def __init__(
        self,
        model_path: str | Path,
        tokenizer_path: str | Path,
        *,
        num_threads: int = 2,
        max_length: int = 256,
    ) -> None:
        import numpy as np  # noqa: PLC0415
        import onnxruntime as ort  # noqa: PLC0415
        from tokenizers import Tokenizer  # noqa: PLC0415

        self._np = np
        self.model_path = str(model_path)
        self.tokenizer_path = str(tokenizer_path)
        self.max_length = max_length

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(self.model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self._tok = Tokenizer.from_file(self.tokenizer_path)
        self._has_token_type_ids = any(i.name == "token_type_ids" for i in self._sess.get_inputs())

    def _encode(self, prefixed: str) -> list[float]:
        np = self._np
        enc = self._tok.encode(prefixed)
        ids_list = enc.ids[: self.max_length] or [0]
        mask_list = enc.attention_mask[: self.max_length] or [1]
        ids = np.array([ids_list], dtype=np.int64)
        mask = np.array([mask_list], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if self._has_token_type_ids:
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = self._sess.run(None, feeds)[0]  # (1, seq, 1024)
        if hidden.shape[-1] != self.dim:
            raise ValueError(f"Expected {self.dim}-dim ONNX embedding, got {hidden.shape[-1]}")
        mask_f = mask[:, :, np.newaxis].astype(np.float32)
        pooled = (hidden * mask_f).sum(axis=1) / np.clip(mask_f.sum(axis=1), 1e-9, None)
        vec = pooled[0]
        norm = float(np.linalg.norm(vec))
        if norm > 0.0:
            vec = vec / norm
        return [float(x) for x in vec]

    def embed_query(self, text: str) -> list[float]:
        return self._encode(f"query: {text}")

    def embed_passage(self, text: str) -> list[float]:
        return self._encode(f"passage: {text}")

    def embed_passages(self, texts: Sequence[str], *, batch_size: int = 16) -> list[list[float]]:
        """Length-sorted mini-batched ONNX passage embedding (3-6x faster than single-item loop on CPU)."""
        if not texts:
            return []
        if len(texts) == 1:
            return [self.embed_passage(texts[0])]

        np = self._np
        pad_id = self._tok.token_to_id("<pad>")
        if pad_id is None:
            pad_id = 1

        prefixed = [f"passage: {t}" for t in texts]
        encs = [self._tok.encode(p) for p in prefixed]
        items: list[tuple[int, list[int], list[int]]] = []
        for idx, enc in enumerate(encs):
            ids_l = enc.ids[: self.max_length] or [0]
            mask_l = enc.attention_mask[: self.max_length] or [1]
            items.append((idx, ids_l, mask_l))

        # Sort by token length so short messages aren't padded to long-message length
        items.sort(key=lambda x: len(x[1]))
        out: list[list[float]] = [[] for _ in texts]
        bsize = max(1, int(batch_size))

        for start in range(0, len(items), bsize):
            chunk = items[start : start + bsize]
            max_len = max(len(x[1]) for x in chunk)
            bs = len(chunk)
            ids = np.full((bs, max_len), pad_id, dtype=np.int64)
            mask = np.zeros((bs, max_len), dtype=np.int64)
            for row_i, (_, ids_l, mask_l) in enumerate(chunk):
                L = len(ids_l)
                ids[row_i, :L] = ids_l
                mask[row_i, :L] = mask_l
            feeds = {"input_ids": ids, "attention_mask": mask}
            if self._has_token_type_ids:
                feeds["token_type_ids"] = np.zeros_like(ids)
            hidden = self._sess.run(None, feeds)[0]  # (bs, max_len, 1024)
            mask_f = mask[:, :, np.newaxis].astype(np.float32)
            pooled = (hidden * mask_f).sum(axis=1) / np.clip(mask_f.sum(axis=1), 1e-9, None)
            norms = np.linalg.norm(pooled, axis=1, keepdims=True)
            pooled = pooled / np.clip(norms, 1e-9, None)
            for row_i, (orig_idx, _, _) in enumerate(chunk):
                out[orig_idx] = pooled[row_i].tolist()
        return out


def default_embedder_paths(search_dirs: Sequence[str | Path] | None = None) -> tuple[Path, Path] | None:
    """Return `(model_onnx, tokenizer_json)` if a local 1024-dim ONNX embedder exists."""
    env_dir = os.environ.get("ALFRED_EMBEDDER_DIR", "").strip()
    candidates: list[Path] = []
    if env_dir:
        candidates.append(Path(env_dir))
    for d in search_dirs or DEFAULT_EMBEDDER_DIRS:
        p = Path(d)
        if p not in candidates:
            candidates.append(p)
    for directory in candidates:
        tok = directory / "tokenizer.json"
        if not tok.is_file():
            continue
        for fname in ("model_quantized.onnx", "model.onnx"):
            mdl = directory / fname
            if mdl.is_file():
                return mdl, tok
    return None


def create_default_embedder(*, num_threads: int = 4) -> Embedder:
    """Create `OnnxE5Embedder` when available, otherwise fall back to `HashingPolishEmbedder`."""
    mode = os.environ.get("ALFRED_EMBEDDER", "auto").strip().lower()
    if mode == "hashing":
        return HashingPolishEmbedder()
    paths = default_embedder_paths()
    if paths is not None:
        model_path, tok_path = paths
        try:
            emb = OnnxE5Embedder(model_path, tok_path, num_threads=num_threads)
            log.info("Loaded OnnxE5Embedder (%d-dim) from %s", emb.dim, model_path)
            return emb
        except Exception as exc:
            log.warning("Could not load OnnxE5Embedder from %s (%s); falling back to HashingPolishEmbedder", model_path, exc)
    return HashingPolishEmbedder()
