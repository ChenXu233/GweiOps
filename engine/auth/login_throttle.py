# engine/auth/login_throttle.py
"""登录失败限频 —— 挡住对密码的在线穷举。

登录接口没有限频:同一个邮箱可以每几十毫秒试一次,scrypt 一次 ~40ms,
一个脚本一分钟能试上千次。限频放在进程内存里(与注册发码同一个口径):
它是为了挡住刷,进程重启丢掉几个计数器比引入一个强依赖更划算。
"""

from __future__ import annotations

import time

# 同一把钥匙(邮箱 + 来源 IP)在窗口里最多失败几次。成功登录会清掉计数。
MAX_FAILURES = 10
WINDOW_S = 15 * 60

_failures: dict[str, list[float]] = {}


def _live(key: str, now: float) -> list[float]:
    stamps = [t for t in _failures.get(key, []) if now - t < WINDOW_S]
    if stamps:
        _failures[key] = stamps
    else:
        _failures.pop(key, None)
    return stamps


def allowed(key: str, now: float | None = None) -> bool:
    """这次能不能再试。窗口里失败次数到顶就拒,过一会儿自动放开。"""
    return len(_live(key, now if now is not None else time.time())) < MAX_FAILURES


def record_failure(key: str, now: float | None = None) -> None:
    _failures.setdefault(key, []).append(now if now is not None else time.time())


def forget(key: str) -> None:
    """登录成功就清掉:一次正确的密码说明不了之前那几次是猜的。"""
    _failures.pop(key, None)


def reset() -> None:
    """测试用:清空全部计数。"""
    _failures.clear()


__all__ = ["MAX_FAILURES", "WINDOW_S", "allowed", "record_failure", "forget", "reset"]
