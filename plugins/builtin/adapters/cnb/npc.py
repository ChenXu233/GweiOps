# plugins/builtin/adapters/cnb/npc.py
"""CNB NPC 角色:怎么叫它、以及对它说什么。

两件事必须只有一处说法,否则各处拼出来的评论迟早不一致:

- **怎么叫**:CNB 上用「@角色(模型)」认出人——**模型不能省**:不带模型的 @角色
  不会被接活(实测 `@npc/CodeBuddy` 没人理,`@npc/CodeBuddy(deepseek-v4.1-flash)` 才回应)。
  (`--work-mode`) 才允许它推代码、开 PR;不带工作模式的 NPC 只会讨论,不会落地。
- **能说什么**:NPC 是仓库外的 AI,提示词里只放它要改的那件事。平台的令牌、内部 id、
  其他工作区的事实一律不进——它不需要,写进去就是把凭据抄给了第三方模型。

纯函数在这里,是为了这两条能被测试钉住,而不是靠调用点自觉。
"""

from __future__ import annotations

from typing import Any

# CNB 上平台自己的 NPC 角色。自定义角色由部署在配置里改,不在这里列。
DEFAULT_ROLE = "npc/CodeBuddy"

# 提示词里允许出现的字段。白名单而非黑名单:新加的内部字段默认不会漏出去。
_PROMPT_FIELDS = ("number", "title", "body", "repo", "base")


def npc_mention(
    prompt: str,
    *,
    role: str = "",
    model: str = "",
    work_mode: bool = True,
) -> str:
    """一条能 @ 到 NPC 的评论。

    `work_mode` 的口径是评论里的 `--work-mode`:它让 NPC 可以改代码并开 PR。
    默认带上——不带的 NPC 只会讨论,"改"就落不了地,也就不从出口走。
    """
    handle = f"@{role or DEFAULT_ROLE}"
    if model:
        handle = f"{handle}({model})"
    lines = [handle, "", (prompt or "").strip()]
    if work_mode:
        lines += ["", "--work-mode"]
    return "\n".join(lines).strip() + "\n"


def npc_prompt(
    *,
    repo: str,
    item: dict[str, Any],
    instruction: str = "",
) -> str:
    """把一件事讲成 NPC 能动手的一段话。

    只取白名单字段:议题号、标题、正文、仓库、目标分支。**不**带令牌、租户、
    平台内部 id——NPC 在外面,它拿到的就是这些。
    """
    number = item.get("number")
    title = str(item.get("title") or "").strip()
    body = str(item.get("body") or item.get("detail") or "").strip()
    base = str(item.get("base") or "").strip()

    lines = [f"仓库:{repo}"]
    if number is not None:
        lines.append(f"议题:{number}")
    if base:
        lines.append(f"目标分支:{base}")
    if title:
        lines += ["", f"标题:{title}"]
    if body:
        lines += ["", "正文:", body]
    if instruction:
        lines += ["", "要求:", instruction.strip()]
    lines += [
        "",
        "改动请用一条合并请求落地,不要直接推默认分支;说明里写清改了什么、为什么。",
    ]
    return "\n".join(lines)


def npc_scope(item: dict[str, Any]) -> dict[str, Any]:
    """留给报告的那一点:NPC 看到了什么。不带正文,免得报告变成第二份仓库内容。"""
    kept = {key: item[key] for key in _PROMPT_FIELDS if key in item}
    if "body" in kept:
        kept["body"] = len(str(kept["body"]))
    return kept
