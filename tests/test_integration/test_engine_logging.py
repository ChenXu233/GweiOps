# tests/test_integration/test_engine_logging.py
"""engine 的 INFO 日志在生产里得看得到。

uvicorn 的 LOGGING_CONFIG 只给 `uvicorn.*` 配了 handler 与级别,root 是 WARNING:
`engine.*` 的 logger.info(建了工作流、插件起了、鉴权开了)一条都看不到 ——
"没记"与"没生效"在事故里分不出来。
"""

from __future__ import annotations

import logging


def test_engine_logger_effective_level_is_info_after_the_app_is_built():
    from engine.api import app as app_module  # noqa: F401 — 导入即配置

    effective = logging.getLogger("engine.api.routes.webhook").getEffectiveLevel()
    assert effective <= logging.INFO, f"engine.* 的有效级别是 {effective},INFO 会被丢"


def test_configuring_logging_reaches_info_and_never_duplicates_handlers():
    from engine.api.app import configure_logging

    root = logging.getLogger()
    before_level = root.level

    configure_logging()
    assert root.handlers, "没有 handler 时 INFO 也到不了 stderr"
    assert root.level <= logging.INFO

    seen: list[str] = []

    class Probe(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            seen.append(record.getMessage())

    probe = Probe(level=logging.INFO)
    root.addHandler(probe)
    try:
        logging.getLogger("engine.probe").info("probe-info-line")
    finally:
        root.removeHandler(probe)
    assert "probe-info-line" in seen, "root 的级别比 INFO 紧,INFO 会被直接丢掉"

    handlers = len(root.handlers)
    configure_logging()
    assert len(root.handlers) == handlers, "重复配置不该叠出一堆 handler"

    root.setLevel(before_level)
