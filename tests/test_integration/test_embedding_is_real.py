# tests/test_integration/test_embedding_is_real.py
"""向量要来自模型,不是来自哈希。

以前 `EmbeddingService` 拿 sha256 的字节铺成 1536 维当向量:形状对、余弦算得出、
方向稳定,但它和语义无关。判重会因此得出一个看着像结论的结论。三条判据:

1. 没配模型时**响亮地说没有**,不返回一条假的向量。
2. 配了模型,向量真的来自那次调用(输入原样过去,返回值原样回来)。
3. 判重会用向量档;向量取不到时退回文本档,并且 `method` 说清是哪个档。
"""

from __future__ import annotations

import asyncio

import pytest

from engine.llm.embedding import DIMENSION, EmbeddingService, EmbeddingUnavailable
from plugins.builtin.agents.sensor.duplicate import DuplicateDetector


class _FakeResponse:
    def __init__(self, vectors):
        self.data = [{"embedding": v} for v in vectors]


class _Recorder:
    """替代 litellm.aembedding:记下调用参数,回一批定长向量。"""

    def __init__(self, dimension=DIMENSION):
        self.dimension = dimension
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return _FakeResponse([[0.01 * i] * self.dimension for i in range(len(kwargs["input"]))])


def _service(monkeypatch, model="text-embedding-3-small", recorder=None):
    service = EmbeddingService(model=model, api_key="k")
    if recorder is not None:
        monkeypatch.setattr("litellm.aembedding", recorder)
    return service


def test_unconfigured_service_refuses_instead_of_inventing_a_vector(monkeypatch):
    service = EmbeddingService(model="", api_key="")
    assert service.configured is False
    with pytest.raises(EmbeddingUnavailable) as caught:
        asyncio.run(service.embed_text("一句话"))
    # 说清该怎么配:人拿到的是下一步,不是"出错了"
    assert "llm_embedding_model" in str(caught.value)


def test_vectors_come_from_the_model_call(monkeypatch):
    recorder = _Recorder()
    service = _service(monkeypatch, recorder=recorder)
    vectors = asyncio.run(service.embed_texts(["甲", "乙"]))
    assert recorder.calls[0]["input"] == ["甲", "乙"]
    assert recorder.calls[0]["model"] == "text-embedding-3-small"
    assert len(vectors) == 2 and len(vectors[0]) == DIMENSION


def test_wrong_dimension_is_refused_at_the_boundary(monkeypatch):
    """模型给 8 维而列要 1536 维:当场拒,不存进去等 insert 撞类型。"""
    service = _service(monkeypatch, recorder=_Recorder(dimension=8))
    with pytest.raises(EmbeddingUnavailable) as caught:
        asyncio.run(service.embed_text("一句话"))
    assert "1536" in str(caught.value)


def test_dedupe_says_which_tier_it_used(monkeypatch):
    issues = [{"id": 1, "title": "登录崩溃", "body": "点一下就闪退"}]
    by_text = asyncio.run(DuplicateDetector().detect_async("登录崩溃", "点一下就闪退", issues))
    assert by_text.method == "text"

    by_vector = asyncio.run(
        DuplicateDetector(embedding_service=_service(monkeypatch, recorder=_Recorder())).detect_async(
            "登录崩溃", "点一下就闪退", issues
        )
    )
    assert by_vector.method == "vector"


def test_dedupe_falls_back_to_text_and_still_says_so(monkeypatch):
    """配了模型但取不到向量:退回文本,`method` 不许冒充 vector。"""

    async def boom(**kwargs):
        raise RuntimeError("模型服务 502")

    service = EmbeddingService(model="text-embedding-3-small", api_key="k")
    monkeypatch.setattr("litellm.aembedding", boom)
    # EmbeddingUnavailable 之外的异常不该被这里吞掉:它是模型真的坏了,不是"没配"。
    with pytest.raises(RuntimeError):
        asyncio.run(service.embed_text("x"))

    # 而"没配模型"这一档,判重会安静地退回文本并如实标注
    plain = DuplicateDetector(embedding_service=EmbeddingService(model="", api_key=""))
    result = asyncio.run(plain.detect_async("t", "b", [{"id": 7, "title": "t", "body": "b"}]))
    assert result.method == "text"
