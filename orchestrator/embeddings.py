"""Local Polish text embeddings (384-dim) for hybrid pgvector + FTS search in memory_l3/l2.

Supports:
- `OnnxE5Embedder`: `intfloat/multilingual-e5-small` ONNX on CPU (when onnxruntime + tokenizers + model available).
- `HashingPolishEmbedder`: zero-dependency 384-dim char/word n-gram projection with Polish diacritic folding
  and prefix stemming (handles Polish inflections like dentysta/dentysty/dentyście cleanly in < 0.2 ms).
"""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol, Sequence

EMBEDDING_DIM = 1024

_PL_TRANS = str.maketrans("ąćęłńóśźżĄĆĘŁŃÓŚŹŻ", "acelnoszzacelnoszz")
_WORD_RE = re.compile(r"[a-z0-9]{2,}")


def format_pgvector(vec: Sequence[float]) -> str:
    """Format a float vector as a PostgreSQL pgvector literal `[0.123456,...]`."""
    return "[" + ",".join(f"{float(x):.6f}" for x in vec) + "]"


class Embedder(Protocol):
    dim: int

    def embed_query(self, text: str) -> list[float]: ...

    def embed_passage(self, text: str) -> list[float]: ...


class HashingPolishEmbedder:
    """Fast, deterministic 384-dim L2-normalized Polish embedder (char n-grams + word stems)."""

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
    """Optional `multilingual-e5-small` ONNX embedder on CPU (384-dim, high Polish semantic accuracy)."""

    dim = EMBEDDING_DIM

    def __init__(self, model_path: str, tokenizer_path: str, *, num_threads: int = 2) -> None:
        import numpy as np  # noqa: PLC0415
        import onnxruntime as ort  # noqa: PLC0415
        from tokenizers import Tokenizer  # noqa: PLC0415

        self._np = np
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = num_threads
        opts.inter_op_num_threads = 1
        self._sess = ort.InferenceSession(model_path, sess_options=opts, providers=["CPUExecutionProvider"])
        self._tok = Tokenizer.from_file(tokenizer_path)

    def _encode(self, prefixed: str) -> list[float]:
        np = self._np
        enc = self._tok.encode(prefixed)
        ids = np.array([enc.ids[:256]], dtype=np.int64)
        mask = np.array([enc.attention_mask[:256]], dtype=np.int64)
        feeds = {"input_ids": ids, "attention_mask": mask}
        if any(i.name == "token_type_ids" for i in self._sess.get_inputs()):
            feeds["token_type_ids"] = np.zeros_like(ids)
        hidden = self._sess.run(None, feeds)[0]  # (1, seq, 384)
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
