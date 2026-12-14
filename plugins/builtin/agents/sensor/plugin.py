# plugins/builtin/agents/sensor/plugin.py
from typing import Dict, Any, List

from engine.plugin_manager.base import PluginBase
from engine.llm.client import LLMService
from engine.llm.embedding import EmbeddingService
from .labeler import LabelGenerator
from .completeness import CompletenessChecker
from .duplicate import DuplicateDetector


class SensorAgent(PluginBase):
    """感知智能体 - 使用 LLM 进行 Issue 分析"""

    def __init__(self, llm_service: LLMService | None = None):
        self.llm = llm_service or LLMService()
        self.labeler = LabelGenerator()
        self.completeness = CompletenessChecker()
        # 向量服务按配置造:没配模型时它 `configured` 为假,判重会自动退回文本档。
        self.embedding = EmbeddingService()
        self.duplicate = DuplicateDetector(
            embedding_service=self.embedding if self.embedding.configured else None
        )

    async def on_startup(self):
        """启动时初始化"""
        pass

    async def on_shutdown(self):
        """关闭时释放资源"""
        pass

    async def health_check(self) -> bool:
        """健康检查"""
        return True

    async def handle_event(self, event: str, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理事件（事件触发）"""
        if event in ("issue.created", "issue.edited"):
            return await self._process_issue(data)
        return {"status": "ignored"}

    async def execute_task(self, task: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """执行任务（调度智能体触发）。

        任务名由清单的 `tasks` 映射给出,这里只认实现里真实存在的四种。
        """
        if task == "label":
            labels = self.labeler.generate(params.get("title", ""), params.get("body", ""))
            return {"labels": labels}
        if task == "check_completeness":
            report = self.completeness.check(params.get("body", ""))
            return {"is_complete": report.is_complete, "missing": report.missing_fields}
        if task == "detect_duplicates":
            # 判重要有对照物。调用方不给就是不查,而不是拿空列表算出"不重复"
            # ——返回的 status 看着像结论,其实是没做。
            existing = params.get("existing_issues") or []
            if not existing:
                return {"status": "skipped", "message": "没有可对比的议题,这次没判重"}
            result = await self.duplicate.detect_async(
                params.get("title", ""),
                params.get("body", ""),
                existing,
            )
            return {
                "is_duplicate": result.is_duplicate,
                "similar_issue_id": result.similar_issue_id,
                "score": result.score,
                # 这一档是语义还是词面,下游要能分辨:两个 0.85 的可信度不一样。
                "method": result.method,
            }
        if task == "analyze":
            return await self._analyze_issue_content(
                params.get("title", ""),
                params.get("body", ""),
            )
        return {"status": "error", "message": f"Unknown task: {task}"}

    async def _analyze_issue_content(self, title: str, body: str) -> Dict[str, Any]:
        """
        使用 LLM 分析 Issue 内容，提供智能分析结果

        Args:
            title: Issue 标题
            body: Issue 内容

        Returns:
            包含分析结果的字典
        """
        # 基础分析
        labels = self.labeler.generate(title, body)
        completeness = self.completeness.check(body)

        # LLM 分析
        system_prompt = """你是一个代码分析专家。请分析以下 Issue 内容，提供：
1. 问题摘要（一句话总结）
2. 问题分类（bug/feature/docs/other）
3. 影响范围评估（low/medium/high/critical）
4. 建议的下一步行动
5. 相关的技术栈或模块

请用 JSON 格式回复，包含以下字段：
- summary: 问题摘要
- category: 问题分类
- impact: 影响范围
- next_steps: 建议的下一步行动（数组）
- related_tech: 相关技术栈（数组）"""

        user_prompt = f"""Issue 标题: {title}

Issue 内容:
{body}

请分析这个 Issue。"""

        try:
            llm_result = await self.llm.call(system_prompt, user_prompt)
            analysis = llm_result.content
            llm_tokens = llm_result.tokens_used
        except Exception as e:
            analysis = f"LLM 分析失败: {str(e)}"
            llm_tokens = 0

        return {
            "status": "ok",
            "labels": labels,
            "is_complete": completeness.is_complete,
            "missing_fields": completeness.missing_fields,
            "completeness_score": completeness.score,
            "llm_analysis": analysis,
            "llm_tokens": llm_tokens,
        }

    def _format_reply(self, analysis: Dict[str, Any]) -> str:
        """
        格式化回复内容，用于 Issue 评论

        Args:
            analysis: 分析结果

        Returns:
            格式化后的 Markdown 文本
        """
        lines = ["## Issue 分析报告\n"]

        # 标签
        if analysis.get("labels"):
            labels_str = ", ".join([f"`{label}`" for label in analysis["labels"]])
            lines.append(f"### 标签\n{labels_str}\n")

        # 判重:只有真的查过(有对照物)才写这一节。没查过不写"不重复"。
        duplicate = analysis.get("duplicate") or {}
        if duplicate.get("is_duplicate"):
            similar = duplicate.get("similar_issue_id")
            lines.append(
                f"### 可能是重复议题\n与 #{similar} 相似"
                f"(分数 {float(duplicate.get('score') or 0):.2f},{duplicate.get('method') or 'text'})"
            )
            lines.append("")

        # 完整性检查
        if not analysis.get("is_complete", True):
            missing = ", ".join(analysis.get("missing_fields", []))
            lines.append(f"### 完整性检查\n")
            lines.append(f"- 缺少字段: {missing}")
            lines.append(f"- 完整性分数: {analysis.get('completeness_score', 0):.0%}\n")

        # LLM 分析
        if analysis.get("llm_analysis"):
            lines.append("### LLM 分析结果\n")
            lines.append(analysis["llm_analysis"])
            lines.append("")

        return "\n".join(lines)

    async def _process_issue(self, data: Dict[str, Any]) -> Dict[str, Any]:
        """处理 Issue 事件(分析 + 判重)。

        判重与感知走同一次调用:调用方给了同仓库已有的议题就是有对照物,判出来的
        结论随 analysis 一起交回去;没给就是没查过,结果里是 `skipped`,而不是
        "不重复"——那两个字在没查过的时候是不成立的结论。
        """
        issue = data.get("issue", {})
        title = issue.get("title", "")
        body = issue.get("body", "")

        # 使用 LLM 分析
        analysis = await self._analyze_issue_content(title, body)

        analysis["duplicate"] = await self.execute_task(
            "detect_duplicates",
            {
                "title": title,
                "body": body,
                "existing_issues": data.get("existing_issues") or [],
            },
        )

        # 格式化回复
        reply = self._format_reply(analysis)

        return {
            **analysis,
            "reply": reply,
        }
