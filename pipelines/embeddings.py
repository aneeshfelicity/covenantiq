"""Embedding backends: fastembed bge-small (384-d) with deterministic hashing fallback."""
from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache

import numpy as np

DIM = 384
_TOK = re.compile(r"[a-z0-9]+(?:\.[0-9]+)*")


class HashEmbedder:
    name = "hash-384"
    dim = DIM

    def embed(self, texts: list[str]) -> np.ndarray:
        out = np.zeros((len(texts), DIM), dtype=np.float32)
        for i, t in enumerate(texts):
            toks = _TOK.findall(t.lower())
            feats = toks + [a + "_" + b for a, b in zip(toks, toks[1:])]
            for f in feats:
                h = int.from_bytes(hashlib.md5(f.encode()).digest()[:8], "little")
                out[i, h % DIM] += 1.0 if (h >> 63) & 1 == 0 else -1.0
            n = np.linalg.norm(out[i])
            if n > 0:
                out[i] /= n
        return out


class FastEmbedder:
    name = "BAAI/bge-small-en-v1.5"
    dim = DIM

    def __init__(self):
        from fastembed import TextEmbedding
        self._m = TextEmbedding(model_name=self.name)
        self.embed(["warmup"])

    def embed(self, texts: list[str]) -> np.ndarray:
        arr = np.array(list(self._m.embed(list(texts))), dtype=np.float32)
        n = np.linalg.norm(arr, axis=1, keepdims=True)
        n[n == 0] = 1.0
        return arr / n


@lru_cache(maxsize=1)
def get_embedder():
    if os.environ.get("EMBEDDINGS", "").lower() == "hash":
        return HashEmbedder()
    try:
        return FastEmbedder()
    except Exception as exc:  # offline / model download failure
        print(f"[embeddings] fastembed unavailable ({type(exc).__name__}); using hashing fallback")
        return HashEmbedder()
