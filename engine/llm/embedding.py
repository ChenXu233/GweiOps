# engine/llm/embedding.py
"""文本向量化:向配置好的模型要向量,拿不到就说拿不到。

这里以前按 sha256 的字节铺成一条 1536 维的"伪向量"。它长得像 embedding、算得出
余弦相似度、连方向都稳定,唯一的问题是**它和语义没有任何关系**:两个意思相反的
句子只要字面不同,相似度就靠哈希运气。那种东西比没有更糟 —— 调用方会以为自己
做了语义去重。

现在只有一条路:模型配了就真调,没配就抛 `EmbeddingUnavailable`,让调用方
如实降级(例如判重退回文本相似度,并在结果里写明用的是哪一档)。

维度也要对得上:向量列是 `vector(1536)`,模型给别的长度就当场拒收,而不是
存进去等 insert 撞类型。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from engine.shared.config import config

# 向量列的宽度。改这里要同时改迁移,否则写入必然撞类型。
DIMENSION = 1536


class EmbeddingUnavailable(RuntimeError):
    """没有可用的向量模型。这不是错误码,是"这一格没配"。"""


@dataclass
class SearchResult:
    """搜索结果数据类。"""

    id: str
    score: float
    content: str
    metadata: dict | None = None


class EmbeddingService:
    """向量嵌入服务。模型与凭据跟着 `llm` scope 走,与对话用的是同一份。"""

    def __init__(
        self,
        model: str | None = None,
        api_key: str | None = None,
        api_base: str | None = None,
        dimension: int = DIMENSION,
    ) -> None:
        # scope 注册是幂等的:这里读配置的模块要先保证 llm 那块被声明过,
        # 不能指望调用方先 import 了别的东西。
        from engine.shared.system_scopes import register_system_scopes

        register_system_scopes()
        settings = config.get_scope_config("llm")
        self.model = (model or settings.get("llm_embedding_model") or "").strip()
        self.api_key = api_key or settings.get("llm_api_key") or ""
        self.api_base = api_base or settings.get("llm_base_url") or ""
        self.dimension = dimension

    @property
    def configured(self) -> bool:
        """配了模型才算配了。只有 key 没有模型时谁也不知道要调哪个模型。"""
        return bool(self.model)

    def _require(self) -> str:
        if not self.configured:
            raise EmbeddingUnavailable(
                "没有配置向量模型:在 llm scope 里填 llm_embedding_model"
                "(例如 text-embedding-3-small),判重才会走语义这一档"
            )
        return self.model

    async def embed_text(self, text: str) -> list[float]:
        vectors = await self.embed_texts([text])
        return vectors[0]

    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """批量取向量。模型返回的维度对不上就当场拒,不存进去等撞列类型。"""
        if not texts:
            return []
        model = self._require()
        try:
            from litellm import aembedding
        except ImportError as exc:  # pragma: no cover - litellm 是硬依赖
            raise EmbeddingUnavailable(f"litellm 不可用:{exc}") from exc

        response = await aembedding(
            model=model,
            input=texts,
            api_key=self.api_key or None,
            api_base=self.api_base or None,
        )
        vectors = [list(item["embedding"]) for item in response.data]
        for vector in vectors:
            if len(vector) != self.dimension:
                raise EmbeddingUnavailable(
                    f"模型 {model} 给的是 {len(vector)} 维,向量列要 {self.dimension} 维;"
                    "换个模型或改迁移里那一列"
                )
        return vectors

    def cosine_similarity(self, vec_a: list[float], vec_b: list[float]) -> float:
        """两个向量的余弦相似度。这里只做算术,不碰模型。"""
        if len(vec_a) != len(vec_b):
            raise ValueError("向量维度必须相同")
        dot = sum(a * b for a, b in zip(vec_a, vec_b))
        norm_a = math.sqrt(sum(a * a for a in vec_a))
        norm_b = math.sqrt(sum(b * b for b in vec_b))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)

    async def search(self, query: str, vectors: list[dict], top_k: int = 5) -> list[SearchResult]:
        """在一组已带 `embedding` 的条目里按相似度取前 k 条。"""
        query_vector = await self.embed_text(query)
        scored = [
            (self.cosine_similarity(query_vector, item["embedding"]), item) for item in vectors
        ]
        scored.sort(key=lambda pair: pair[0], reverse=True)
        return [
            SearchResult(
                id=item["id"],
                score=score,
                content=item.get("content", ""),
                metadata=item.get("metadata"),
            )
            for score, item in scored[:top_k]
        ]


def embedding_service() -> EmbeddingService:
    """按当前配置造一个。没配时返回的对象 `configured` 为假,不用在这里抛。"""
    return EmbeddingService()


__all__ = [
    "DIMENSION",
    "EmbeddingService",
    "EmbeddingUnavailable",
    "SearchResult",
    "embedding_service",
]
