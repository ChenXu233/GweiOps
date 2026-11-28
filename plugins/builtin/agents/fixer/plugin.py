from typing import Any, Dict

from engine.plugin_manager.base import PluginBase
from .files_generator import generate_files
from .generator import PatchGenerator
from .reviewer import CodeReviewer


class FixerAgent(PluginBase):
    """修复智能体:补丁要能提交,不是一段模板。"""

    def __init__(self):
        self.patch_generator = PatchGenerator()
        self.reviewer = CodeReviewer()

    async def on_startup(self):
        pass

    async def on_shutdown(self):
        pass

    async def health_check(self) -> bool:
        return True

    async def handle_event(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        if event in ("diagnosis.complete", "issue.analyzed"):
            return await self._generate_fix(data)
        return {"status": "ignored"}

    async def execute_task(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        if task == "generate_patches":
            return await self._patch_payload(params)
        if task == "review_code":
            result = self.reviewer.review(params.get("code", ""), params.get("language", "python"))
            return {
                "score": result.score,
                "summary": result.summary,
                "issues": [
                    {"severity": i.severity, "message": i.message, "line": i.line} for i in result.issues
                ],
            }
        return {"status": "error", "message": f"Unknown task: {task}"}

    async def _patch_payload(self, params: Dict[str, Any]) -> Dict[str, Any]:
        """按议题生成可提交的文件;生成不出就返回空列表,不拿模板凑数。"""
        repo = str(params.get("repo") or "")
        title = str(params.get("title") or "")
        body = str(params.get("body") or "")
        issue_number = int(params.get("issue_number") or 0)
        if not repo:
            return {"patches": [], "reason": "没有仓库身份,无法生成可提交的改动"}

        produced = await generate_files(
            repo=repo, issue_number=issue_number, title=title, body=body
        )
        files = produced["files"]
        if not files:
            return {"patches": [], "reason": produced["summary"]}

        return {
            "patches": [
                {
                    "type": "PROPER",
                    "files": files,
                    "risk": "Low",
                    "description": produced["summary"],
                }
            ]
        }

    async def _generate_fix(self, data: Dict[str, Any]) -> Dict[str, Any]:
        issue = data.get("issue", {})
        payload = await self._patch_payload(
            {
                "repo": data.get("repo", ""),
                "issue_number": data.get("issue_number", 0),
                "title": issue.get("title", ""),
                "body": issue.get("body", ""),
            }
        )
        return {"status": "ok", **payload}
