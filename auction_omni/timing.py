"""单轮时延测量。

一条龙的运行循环里，一帧的耗时分布在四段：截图、OCR、决策（含估值/算子）、执行（点击）。
上真机前必须知道这四段各占多少，否则"p99 < 1s"只是一个写在文档里的愿望。

设计约束：

* 只用 ``time.perf_counter``，不引入依赖，也不依赖系统时钟（测试注入 ``clock``）；
* 测量本身不许改变行为：任何一段失败都只丢一条 ``perf`` 事件，不影响决策；
* 数值单位统一为毫秒的浮点，落日志时取整，避免 JSON 里出现长尾小数。
"""

from __future__ import annotations

import time
from collections.abc import Callable

__all__ = ["StageTimer", "budget_verdict", "format_ms"]

#: 一段都没测得时的占位键，保证 ``perf`` 事件的键集合稳定（日志消费方不必判键存在）。
STAGES: tuple[str, ...] = ("capture", "ocr", "board", "decide", "bridge", "act")

WARN_RATIO = 0.8


def format_ms(value: float) -> int:
    """毫秒取整；负数与 NaN 一律收敛成 0（测量失败不该污染统计）。"""
    if value != value or value < 0:  # NaN 或负值
        return 0
    return int(round(value))


class StageTimer:
    """按"打点"累计分段耗时的秒表。

    用法::

        timer = StageTimer()
        ...                      # capture
        timer.mark("capture")
        ...                      # ocr
        timer.mark("ocr")
        timer.report()           # {"capture": 42, "ocr": 118, ...}

    两次打点之间记到"后一个 mark 的名字"上；未打点的段不出现在 ``report`` 里，
    但 :data:`STAGES` 里所有段都会以 0 补齐，便于日志对齐。
    """

    def __init__(self, clock: Callable[[], float] | None = None) -> None:
        self._clock = clock or time.perf_counter
        self._marks: list[tuple[str, float]] = [("__start__", self._clock())]

    def mark(self, name: str) -> None:
        """在当前时刻给 ``name`` 收尾。"""
        self._marks.append((name, self._clock()))

    def span_ms(self, name: str) -> float:
        """取某一段的毫秒数；没测到返回 0。"""
        for idx, (mark_name, at) in enumerate(self._marks):
            if mark_name != name or idx == 0:
                continue
            return (at - self._marks[idx - 1][1]) * 1000.0
        return 0.0

    def total_ms(self) -> float:
        """从第一次打点到最后一次打点的总时长。"""
        return (self._marks[-1][1] - self._marks[0][1]) * 1000.0

    def report(self) -> dict[str, int]:
        """给 ``perf`` 事件用的扁平字典。"""
        out: dict[str, int] = {name: format_ms(self.span_ms(name)) for name in STAGES}
        out["total_ms"] = format_ms(self.total_ms())
        return out


def budget_verdict(
    total_ms: float,
    target_ms: float = 1000.0,
    warn_ratio: float = WARN_RATIO,
) -> tuple[str, str]:
    """把总耗时判成 ``ok`` / ``warn`` / ``over`` 三态。

    ``over`` 只是日志与告警，**不**参与任何交易决策：慢一帧不该导致弃牌，
    但如果它悄悄变成常态，p99 验收就永远过不了。
    """
    if target_ms <= 0:
        return "ok", "未设预算"
    limit = float(target_ms)
    if total_ms > limit:
        return "over", f"{format_ms(total_ms)}ms > {format_ms(limit)}ms"
    if total_ms > limit * max(0.0, min(1.0, warn_ratio)):
        return "warn", f"{format_ms(total_ms)}ms 接近 {format_ms(limit)}ms"
    return "ok", ""
