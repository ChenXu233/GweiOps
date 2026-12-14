# engine/shared/metrics.py
"""进程内指标:计数器、仪表盘、观测汇总,以及 Prometheus 的文本口径。

这里**不留历史**。每一次 `increment` / `observe` 都只更新当前值,不往一个 list
里追加一条 —— 长跑进程里那种 list 只会涨,涨到某一天被 OOM 杀掉,而杀掉的是
一个本来只想记账的模块。要趋势的人去 Prometheus 拉,不要在这里攒。

三条语义:

- `increment` 只增不减(计数器),`set_gauge` 可上可下,`observe` 只记次数与总和。
  观测不存样本点:分位数要样本点才能算,那是 Prometheus 的活,不是进程的。
- 序列的键是 `name{label=value,...}`。标签值来自运行时,写进去就再也删不掉,
  所以**不要拿用户输入当标签**(议题号、PR 号这类会无限长)。
- `snapshot()` 是给人看的读模型,`render_prometheus()` 是给 Prometheus 抓的。
  两份口径同源,不各写一遍数字。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from collections import defaultdict
from typing import Iterable


@dataclass
class Metric:
    name: str
    value: float
    labels: dict[str, str] = field(default_factory=dict)
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _series_key(name: str, labels: dict[str, str] | None) -> str:
    """序列的稳定键。排序后再拼,标签写法的先后不影响同一序列。"""
    if not labels:
        return name
    label_str = ",".join(f"{k}={v}" for k, v in sorted(labels.items()))
    return f"{name}{{{label_str}}}"


class MetricsCollector:
    """指标收集器。只存当前值,不存历史。"""

    def __init__(self) -> None:
        self._counters: dict[str, float] = defaultdict(float)
        self._counter_labels: dict[str, dict[str, str]] = {}
        self._gauges: dict[str, float] = {}
        self._gauge_labels: dict[str, dict[str, str]] = {}
        # 观测只留 (次数, 总和):分位数要有样本点才算得出,而那正是这里不该攒的东西。
        self._obs_counts: dict[str, int] = defaultdict(int)
        self._obs_sums: dict[str, float] = defaultdict(float)
        self._obs_labels: dict[str, dict[str, str]] = {}
        self._started = datetime.now(timezone.utc)

    # ---- 写 ----

    def increment(
        self, name: str, labels: dict[str, str] | None = None, amount: float = 1
    ) -> None:
        """计数器只增:同一条序列累加,不新增行。"""
        key = _series_key(name, labels)
        self._counters[key] += amount
        if labels:
            self._counter_labels[key] = dict(labels)

    def set_gauge(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        """仪表盘值:可上可下,只覆盖。"""
        key = _series_key(name, labels)
        self._gauges[key] = value
        if labels:
            self._gauge_labels[key] = dict(labels)

    def observe(self, name: str, value: float, labels: dict[str, str] | None = None) -> None:
        """一次观测:只累加次数与总和。"""
        key = _series_key(name, labels)
        self._obs_counts[key] += 1
        self._obs_sums[key] += value
        if labels:
            self._obs_labels[key] = dict(labels)

    # ---- 读 ----

    def snapshot(self, prefix: str | None = None) -> list[Metric]:
        """当前各时间序列的值,可按名称前缀过滤。"""
        rows: list[Metric] = []
        for key, value in self._counters.items():
            if prefix and not key.startswith(prefix):
                continue
            name, labels = _split(key, self._counter_labels)
            rows.append(Metric(name=name, value=value, labels=labels))
        for key, value in self._gauges.items():
            if prefix and not key.startswith(prefix):
                continue
            name, labels = _split(key, self._gauge_labels)
            rows.append(Metric(name=name, value=value, labels=labels))
        for key, value in self._obs_sums.items():
            if prefix and not key.startswith(prefix):
                continue
            name, labels = _split(key, self._obs_labels)
            # 人看的读模型里,一条观测序列给的是平均值 —— 只有总和会让人
            # 把"慢一次"和"慢一百次"看成同一个数。
            count = self._obs_counts.get(key, 0) or 1
            rows.append(Metric(name=name, value=value / count, labels=labels))
        return sorted(rows, key=lambda m: (m.name, sorted(m.labels.items())))

    def sum_metric(self, name: str, labels: dict[str, str] | None = None) -> float:
        """汇总同名(且匹配给定标签)序列的当前值;计数器语义下即总增量。"""
        total = 0.0
        for metric in self.snapshot(prefix=name):
            if metric.name != name:
                continue
            if labels and any(metric.labels.get(k) != v for k, v in labels.items()):
                continue
            total += metric.value
        return total

    def get_counter(self, name: str, labels: dict[str, str] | None = None) -> float:
        return self._counters.get(_series_key(name, labels), 0.0)

    def get_gauge(self, name: str, labels: dict[str, str] | None = None) -> float | None:
        return self._gauges.get(_series_key(name, labels))

    def observed(self, name: str, labels: dict[str, str] | None = None) -> tuple[int, float]:
        """一条观测序列的 (次数, 总和)。要平均值自己除。"""
        key = _series_key(name, labels)
        return self._obs_counts.get(key, 0), self._obs_sums.get(key, 0.0)

    def series_count(self) -> int:
        """现在有多少条序列。长跑时看这个数就知道标签是不是在无限长。"""
        return len(self._counters) + len(self._gauges) + len(self._obs_sums)

    # ---- Prometheus 文本口径 ----

    def render_prometheus(self, extra_info: dict[str, str] | None = None) -> str:
        """按 Prometheus 文本格式(0.0.4)导出当前值。

        观测序列导出成 `_count` + `_sum` 两条并标 `summary` —— 没有分位数就不写
        分位数,这不是缺:一个写不出来的数比没有那个数更糟。`_sum` 在 Prometheus
        里按计数器读,而我们只累加、从不减,口径对得上。
        """
        lines: list[str] = []
        if extra_info:
            lines.append("# HELP gwei_instance_info 这个进程是谁(值恒为 1)")
            lines.append("# TYPE gwei_instance_info gauge")
            lines.append(f"gwei_instance_info{_labels(extra_info)} 1")
        lines.append("# HELP gwei_instance_start_time_seconds 进程启动时刻")
        lines.append("# TYPE gwei_instance_start_time_seconds gauge")
        lines.append(
            f"gwei_instance_start_time_seconds {self._started.timestamp():.3f}"
        )

        for key, value in sorted(self._counters.items()):
            name, labels = _split(key, self._counter_labels)
            lines.append(f"# TYPE {name} counter")
            lines.append(f"{name}{_labels(labels)} {_number(value)}")

        for key, value in sorted(self._gauges.items()):
            name, labels = _split(key, self._gauge_labels)
            lines.append(f"# TYPE {name} gauge")
            lines.append(f"{name}{_labels(labels)} {_number(value)}")

        for key, total in sorted(self._obs_sums.items()):
            name, labels = _split(key, self._obs_labels)
            count = self._obs_counts.get(key, 0)
            lines.append(f"# TYPE {name} summary")
            lines.append(f"{name}_count{_labels(labels)} {count}")
            lines.append(f"{name}_sum{_labels(labels)} {_number(total)}")

        return "\n".join(lines) + "\n"


def _split(key: str, label_store: dict[str, dict[str, str]]) -> tuple[str, dict[str, str]]:
    """从序列键取回 (指标名, 标签)。标签取值以写入时那份为准,不再解析字符串。"""
    head = key.split("{", 1)[0]
    return head, dict(label_store.get(key, {}))


def _labels(labels: dict[str, str]) -> str:
    if not labels:
        return ""
    body = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items()))
    return "{" + body + "}"


def _escape(value: str) -> str:
    """Prometheus 文本格式的反斜杠、引号、换行都要转义,否则整份抓取会解析失败。"""
    return str(value).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _number(value: float) -> str:
    """整数值不写成 3.0:计数器看着是小数会让人怀疑口径。"""
    if isinstance(value, int) or float(value).is_integer():
        return str(int(value))
    return repr(float(value))


# 全局指标实例
metrics = MetricsCollector()


__all__ = ["Metric", "MetricsCollector", "metrics"]
