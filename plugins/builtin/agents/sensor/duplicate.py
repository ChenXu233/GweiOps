# plugins/builtin/agents/sensor/duplicate.py
"""判重:有向量模型时走语义,没有就退回文本相似度,并说清用的是哪一档。

两档的结论长得一样,可信度差很远。"退了文本相似度却不说"会让下游以为
"不重复"是语义判断的结果 —— 那是一个看着像结论、其实不是的东西。
所以 `method` 跟着结果一起返回。
"""

from __future__ import annotations

from dataclasses import dataclass

from engine.llm.embedding import EmbeddingService, EmbeddingUnavailable


@dataclass
class DuplicateResult:
    is_duplicate: bool
    similar_issue_id: int | None
    score: float
    # vector = 按语义算的;text = 按词面重叠算的。下游要能分辨这两件事。
    method: str = "text"


class DuplicateDetector:
    """检测重复 Issue。有向量服务走向量,否则退到词面相似度。"""

    def __init__(self, threshold: float = 0.8, embedding_service: EmbeddingService | None = None):
        self.threshold = threshold
        self.embedding_service = embedding_service

    async def detect_async(
        self,
        title: str,
        body: str,
        existing_issues: list[dict],
    ) -> DuplicateResult:
        """异步检测。配了向量模型就用它,取不到向量时退回文本并标明。"""
        if not existing_issues:
            return DuplicateResult(is_duplicate=False, similar_issue_id=None, score=0.0)

        combined = f"{title} {body}"
        if self.embedding_service is not None:
            try:
                return await self._detect_with_vectors(combined, existing_issues)
            except EmbeddingUnavailable:
                # 配了模型但不通(没配 key、模型报错、维度不对):退回文本,
                # 但结果里 method 会是 text,不会冒充语义判重的结论。
                pass
        return self.detect(title, body, existing_issues)

    def detect(
        self,
        title: str,
        body: str,
        existing_issues: list[dict],
    ) -> DuplicateResult:
        """同步检测:词面 Jaccard 相似度。"""
        if not existing_issues:
            return DuplicateResult(is_duplicate=False, similar_issue_id=None, score=0.0)

        combined = f"{title} {body}".lower()
        best_score = 0.0
        best_issue_id = None

        for issue in existing_issues:
            existing_combined = f"{issue.get('title', '')} {issue.get('body', '')}".lower()
            score = self._calculate_similarity(combined, existing_combined)
            if score > best_score:
                best_score = score
                best_issue_id = issue.get("id")

        is_duplicate = best_score >= self.threshold
        return DuplicateResult(
            is_duplicate=is_duplicate,
            similar_issue_id=best_issue_id if is_duplicate else None,
            score=best_score,
            method="text",
        )

    async def _detect_with_vectors(
        self,
        text: str,
        existing_issues: list[dict],
    ) -> DuplicateResult:
        """按语义算。议题行上已经存着的向量直接用,省一次调用。"""
        query_embedding = await self.embedding_service.embed_text(text)

        pending = [
            issue for issue in existing_issues if not _stored_embedding(issue.get("embedding"))
        ]
        fresh = await self.embedding_service.embed_texts(
            [f"{issue.get('title', '')} {issue.get('body', '')}" for issue in pending]
        ) if pending else []
        generated = {id(issue): vector for issue, vector in zip(pending, fresh)}

        best_score = 0.0
        best_issue_id = None
        for issue in existing_issues:
            vector = _stored_embedding(issue.get("embedding")) or generated.get(id(issue))
            if not vector:
                continue
            score = self.embedding_service.cosine_similarity(query_embedding, vector)
            if score > best_score:
                best_score = score
                best_issue_id = issue.get("id")

        is_duplicate = best_score >= self.threshold
        return DuplicateResult(
            is_duplicate=is_duplicate,
            similar_issue_id=best_issue_id if is_duplicate else None,
            score=best_score,
            method="vector",
        )

    def _calculate_similarity(self, text_a: str, text_b: str) -> float:
        """词面 Jaccard 相似度。"""
        words_a = set(text_a.split())
        words_b = set(text_b.split())
        if not words_a or not words_b:
            return 0.0
        return len(words_a & words_b) / len(words_a | words_b)


def _stored_embedding(value: object) -> list[float] | None:
    """调用方带过来的向量:可能是列表、可能是 `[0.1,0.2]` 这样的字符串,也可能是别的。

    判据只有一条:能当一串浮点数用就算有。取不出来就当没有,不去猜。
    """
    if not value:
        return None
    if isinstance(value, (list, tuple)):
        return list(value) if value else None
    if isinstance(value, str):
        try:
            parsed = [float(part) for part in value.strip("[]").split(",") if part.strip()]
        except ValueError:
            return None
        return parsed or None
    return None
