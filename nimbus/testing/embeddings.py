"""Детерминированный имитатор эмбеддингов для контрактных тестов."""

import hashlib
import re

from nimbus.agent.embeddings import _normalize
from nimbus.settings import EmbeddingSettings


class HashEmbeddings:
    """Мешок словесных основ и символьных триграмм, захешированных в 384 измерения.
    Лексически осмысленный и полностью детерминированный: годится для контрактных тестов."""

    dim = 384

    def __init__(self, cfg: EmbeddingSettings | None = None):
        self.model = "hash-384"

    async def aclose(self):
        pass

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        words = re.findall(r"[\wё]+", text.lower())
        feats = [w[:6] for w in words] + [w[i : i + 3] for w in words for i in range(max(1, len(w) - 2))]
        for f in feats:
            h = int.from_bytes(hashlib.blake2b(f.encode(), digest_size=8).digest(), "big")
            v[h % self.dim] += 1.0 if (h >> 32) & 1 else -1.0
        return _normalize(v)

    async def embed_passages(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    async def embed_query(self, text: str) -> list[float]:
        return self._vec(text)

    async def available(self) -> dict:
        return {"ok": True, "mock": True}
