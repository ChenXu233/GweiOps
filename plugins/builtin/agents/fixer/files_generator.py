# plugins/builtin/agents/fixer/files_generator.py
"""按议题生成可提交的文件内容。

平台把仓库与议题事实交给这里,这里只回答“要改哪几个文件、每个文件写什么”。
路径安全与是否真的提交由平台与效果闸门决定。
"""

from __future__ import annotations

import json
import re
from typing import Any

from engine.llm.client import LLMService

SYSTEM = """你是维护这个仓库的工程师。只输出一个 JSON 对象,不要解释、不要代码围栏。

格式:
{"files":[{"path":"相对路径","content":"完整文件内容"}],"summary":"一句话说明改了什么"}

规则:
1. 只改与议题直接相关的文件,能新建就新建,不要顺手重构;
2. path 必须是仓库内相对路径,不能以 / 开头,不能含 ..;
3. content 是文件的完整内容(不是 diff);
4. 议题信息不足、无法安全改动时,输出 {"files":[],"summary":"原因"}。"""

JSON_BLOCK = re.compile(r"\{.*\}", re.S)


def _safe_path(path: str) -> bool:
    if not path or path.startswith("/") or "\\" in path:
        return False
    return not any(seg in ("..", "") for seg in path.split("/"))


def parse_files(reply: str) -> dict[str, Any]:
    """模型回复 → {files, summary}。解析不出来就是没有补丁,不猜。"""
    text = (reply or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text.split("\n", 1)[1] if "\n" in text else text
    match = JSON_BLOCK.search(text)
    if match is None:
        return {"files": [], "summary": "模型没有给出可解析的改动"}
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return {"files": [], "summary": "模型给出的改动不是合法 JSON"}
    if not isinstance(data, dict):
        return {"files": [], "summary": "模型给出的改动不是对象"}
    files: list[dict[str, str]] = []
    for item in data.get("files") or []:
        if not isinstance(item, dict):
            continue
        path = str(item.get("path") or "").strip()
        content = item.get("content")
        if not _safe_path(path) or not isinstance(content, str):
            continue
        files.append({"path": path, "content": content})
    summary = str(data.get("summary") or "").strip()
    return {"files": files, "summary": summary or ("改动了 %d 个文件" % len(files))}


async def generate_files(
    *,
    repo: str,
    issue_number: int,
    title: str,
    body: str,
    llm: LLMService | None = None,
) -> dict[str, Any]:
    """调一次模型,返回 {files, summary}。没有模型时如实返回空。"""
    service = llm or LLMService()
    if not service.enabled:
        return {"files": [], "summary": "没有配置模型,本次不产出改动"}
    user = (
        f"仓库:{repo}\n议题编号:{issue_number}\n议题标题:{title}\n\n"
        f"议题内容:\n{body[:4000]}\n\n"
        "请给出完成这条议题所需的最小改动。"
    )
    result = await service.call(SYSTEM, user)
    return parse_files(getattr(result, "content", "") or "")


__all__ = ["generate_files", "parse_files"]
