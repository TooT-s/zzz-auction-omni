"""事件日志汇总：真局演练时用来判断"能不能开 timing_gate"。

输入就是 ``data/events.jsonl`` 的行（``_log_json`` 写的那种）。这里只做纯计算，
不读文件、不碰 OCR：好让加载器/UI 也能复用同一套口径。

三个要回答的问题：

1. **倒计时到底读到了没有**——``countdown.missing_rate`` 高到 0.3 以上就别开
   ``timing_gate``，否则一半的回合会被"读不到 → 放行"这条降级路径默默吃掉；
2. **推迟了几次**——``timing.defer`` 与 ``timing.deferred_seconds`` 说明闸门是否
   在按预期工作（一直推迟到 1s 说明 ROI 可能在读别处的数字）；
3. **每段耗时**——§8 延迟预算的实测来源，也是"要不要换引擎"的唯一依据。
"""

from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

__all__ = ["PERF_STAGES", "quantile", "summarize"]

PERF_STAGES = ("capture", "ocr", "board", "decide", "bridge", "act")


def quantile(values: Iterable[float], q: float) -> float:
    """线性插值分位数（无样本返回 0.0；样本会被排序的副本，不改入参）。"""
    data = sorted(float(v) for v in values)
    if not data:
        return 0.0
    q = min(1.0, max(0.0, float(q)))
    if len(data) == 1:
        return data[0]
    pos = q * (len(data) - 1)
    low = int(pos)
    high = min(low + 1, len(data) - 1)
    frac = pos - low
    return data[low] * (1.0 - frac) + data[high] * frac


def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def summarize(events: Iterable[dict[str, Any]]) -> dict[str, Any]:
    """把事件流压成一份可打印的汇总。坏行/缺字段一律跳过，不抛。"""
    kinds: Counter[str] = Counter()
    perf: dict[str, list[float]] = {stage: [] for stage in PERF_STAGES}
    perf_total: list[float] = []
    countdown_values: list[int] = []
    decisions = 0
    countdown_missing = 0
    deferred: list[int] = []
    floors: Counter[str] = Counter()

    for event in events or ():
        if not isinstance(event, dict):
            continue
        kind = str(event.get("kind") or "")
        if not kind:
            continue
        kinds[kind] += 1
        if kind == "perf":
            for stage in PERF_STAGES:
                value = event.get(stage)
                if isinstance(value, (int, float)):
                    perf[stage].append(float(value))
            total = event.get("total_ms")
            if isinstance(total, (int, float)):
                perf_total.append(float(total))
        elif kind in ("final_plan", "bid_attempt", "timing_defer"):
            decisions += 1
            value = _as_int(event.get("countdown_sec"))
            if value is None:
                value = _as_int(event.get("seconds_left"))
            if value is None:
                countdown_missing += 1
            else:
                countdown_values.append(value)
            if kind == "timing_defer" and value is not None:
                deferred.append(value)
        elif kind == "guard_block":
            floors[str(event.get("reason") or "unknown")] += 1

    stage_rows = {
        stage: {
            "n": len(values),
            "p50": round(quantile(values, 0.5), 1),
            "p95": round(quantile(values, 0.95), 1),
            "max": round(max(values), 1) if values else 0.0,
        }
        for stage, values in perf.items()
    }
    return {
        "total_events": sum(kinds.values()),
        "kinds": dict(kinds.most_common(12)),
        "countdown": {
            "samples": len(countdown_values),
            "missing": countdown_missing,
            "missing_rate": round(countdown_missing / decisions, 3) if decisions else 0.0,
            "median": round(quantile(countdown_values, 0.5), 1),
            "hist": dict(sorted(Counter(countdown_values).items())),
        },
        "timing": {"decisions": decisions, "defer": len(deferred), "deferred_seconds": sorted(deferred)},
        "perf": {
            "stages": stage_rows,
            "total": {
                "n": len(perf_total),
                "p50": round(quantile(perf_total, 0.5), 1),
                "p95": round(quantile(perf_total, 0.95), 1),
            },
        },
        "guard_blocks": dict(floors),
    }
