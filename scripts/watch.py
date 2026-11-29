# scripts/watch.py
"""盯一个外部任务,把变化写进日志 —— 占对话轮次的等待交给它。

用法(仓库根):

    python -m scripts.watch --repo ChenXu233/gweiops --sn cnb-xxx --issue 64

它按 `--interval` 查 CNB 构建状态,状态变化才落一行;构建进入终态后
查一次 issue 评论,写结论并退出。日志默认落 `var/watch/<repo>-<sn>.log`。
"""

from __future__ import annotations

import argparse
import datetime as dt
import shutil
import subprocess
import sys
import time
from pathlib import Path

TERMINAL = {"success", "error", "stop", "stopped", "skipped", "cancel", "cancelled"}
DASH = "-"


def _now() -> str:
    return dt.datetime.now().strftime("%H:%M:%S")


def _run(args: list[str]) -> str:
    cnb = shutil.which("cnb")
    if not cnb:
        return "ERROR: cnb 不在 PATH 上"
    try:
        done = subprocess.run(
            [cnb, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return "ERROR: cnb 超时"
    return (done.stdout or "") + (done.stderr or "")


def build_status(repo: str, sn: str) -> str:
    text = _run(["build", "get-build-status", "--repo", repo, "--sn", sn])
    # CLI 先打一行 HTTP `status: 200`,构建自己的状态在 data 里:取最后一个。
    found = ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("status:"):
            found = line.split(":", 1)[1].strip()
    return found or "unknown"


def issue_comments(repo: str, issue: str) -> str:
    text = _run(["issues", "list-issue-comments", "--repo", repo, "--number", issue])
    authors = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("username:"):
            authors.append(line.split(":", 1)[1].strip())
    if not authors:
        return "没有评论"
    npc = [name for name in authors if "/" in name]
    if npc:
        suffix = ";NPC 已回复:" + ", ".join(npc[:3])
    else:
        suffix = ";暂无 NPC 回复"
    return str(len(authors)) + " 条评论" + suffix


def main() -> int:
    parser = argparse.ArgumentParser(description="后台盯一个 CNB 构建/issue")
    parser.add_argument("--repo", required=True, help="组织/仓库")
    parser.add_argument("--sn", default="", help="构建号")
    parser.add_argument("--issue", default="", help="issue 编号,终态时看评论")
    parser.add_argument("--interval", type=int, default=60, help="轮询间隔秒")
    parser.add_argument("--timeout", type=int, default=3600, help="总超时秒")
    parser.add_argument("--log", default="", help="日志路径")
    args = parser.parse_args()

    if not args.sn and not args.issue:
        parser.error("--sn 与 --issue 至少给一个")

    slug = args.sn or ("issue-" + args.issue)
    default_log = Path("var/watch") / (args.repo.replace("/", "-") + "-" + slug + ".log")
    log_path = Path(args.log) if args.log else default_log
    log_path.parent.mkdir(parents=True, exist_ok=True)

    head = "开始盯 " + args.repo + " sn=" + (args.sn or DASH) + " issue=" + (args.issue or DASH)
    started = time.time()
    last = ""

    def emit(message: str) -> None:
        line = "[" + _now() + "] " + message
        with log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
        print(line, flush=True)

    emit(head + ",间隔 " + str(args.interval) + "s")

    while True:
        if time.time() - started > args.timeout:
            emit("超时退出,最后状态 " + (last or "未知"))
            return 3

        current = build_status(args.repo, args.sn) if args.sn else "unknown"
        if current != last:
            emit("构建状态 " + current)
            last = current

        if current in TERMINAL:
            if args.issue:
                emit("issue #" + args.issue + ":" + issue_comments(args.repo, args.issue))
            emit("结束")
            return 0 if current == "success" else 1

        time.sleep(max(10, args.interval))


if __name__ == "__main__":
    sys.exit(main())
