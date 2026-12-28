"""结算对账：把"这一局到底赚了多少"钉死，而不是靠相减猜。

挂机账目最容易出的三种错，这里各有一条判据：

1. **串局**——结算画面还没切走，下一局的数字被写进上一局。
   判据：``belongs_to_current_match`` 比对 match_id / 回合号，归属不明就拒绝入账。
2. **多源打架**——预测器回报、画面 OCR、本地账本三者数值不同。
   判据：按字段逐项取"权威序"（预测器 > 画面 > 账本推算），并记录每个字段来源。
3. **余额漂移**——花费对不上余额变化（买了东西没记账，或记了没买到）。
   判据：``reconcile_lobby_balance`` 用容差判 ok / 意外支出 / 意外入账。

对账失败**不改写**已有记录（宁可留着可疑数字并标注，也不要悄悄改掉证据）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

MONEY_KEYS = ("clue_spend", "final_bid", "box_value", "dividend", "net", "entry_fee")


def _as_int(value: Any) -> Optional[int]:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class SettlementInfo:
    match_id: str = ""
    won: Optional[bool] = None
    fields: dict[str, int] = field(default_factory=dict)
    sources: dict[str, str] = field(default_factory=dict)
    conflicts: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        return {
            "match_id": self.match_id,
            "won": self.won,
            "fields": dict(self.fields),
            "sources": dict(self.sources),
            "conflicts": list(self.conflicts),
        }


def resolve_settlement(
    *,
    match_id: str,
    predictor: Optional[dict[str, Any]] = None,
    screen: Optional[dict[str, Any]] = None,
    ledger: Optional[dict[str, Any]] = None,
) -> SettlementInfo:
    """逐字段取权威值。``predictor`` 是预测器回报，``screen`` 是画面 OCR。"""
    layers: list[tuple[str, dict[str, Any]]] = []
    if predictor:
        layers.append(("predictor", predictor))
    if screen:
        layers.append(("screen", screen))
    if ledger:
        layers.append(("ledger", ledger))

    fields: dict[str, int] = {}
    sources: dict[str, str] = {}
    conflicts: list[str] = []
    for key in MONEY_KEYS:
        seen: list[tuple[str, int]] = []
        for name, src in layers:
            val = _as_int(src.get(key))
            if val is not None:
                seen.append((name, val))
        if not seen:
            continue
        winner_name, winner_val = seen[0]
        fields[key] = winner_val
        sources[key] = winner_name
        others = {v for _, v in seen[1:]}
        if others and any(v != winner_val for v in others):
            conflicts.append(f"{key}: " + ", ".join(f"{n}={v}" for n, v in seen))

    won = None
    for src in (predictor, screen):
        if src and isinstance(src.get("won"), bool):
            won = bool(src["won"])
            break

    return SettlementInfo(match_id=match_id, won=won, fields=fields, sources=sources,
                          conflicts=tuple(conflicts))


def belongs_to_current_match(
    info: SettlementInfo,
    current_match_id: str,
    *,
    round_num: Optional[int] = None,
    expected_match_id: Optional[str] = None,
) -> tuple[Optional[bool], str]:
    """结算归属判定。返回 ``(True/False/None, 理由)``；``None`` = 判不了。"""
    expect = expected_match_id or current_match_id
    got = (info.match_id or "").strip()
    if not got:
        return None, "结算信息没有 match_id，无法确认归属"
    if expect and got == expect:
        return True, "match_id 一致"
    if expect and got != expect:
        return False, f"match_id 不一致（结算 {got} ≠ 当前 {expect}）"
    if round_num is not None and round_num < 0:
        return False, f"回合号异常 {round_num}"
    return None, "缺少可比对标识"


def reconcile_lobby_balance(
    previous: Optional[int],
    current: Optional[int],
    expected_spend: int = 0,
    *,
    tolerance: int = 0,
) -> dict[str, Any]:
    """大厅余额对账：``当前余额`` 相对 ``上次余额 − 预期花费`` 的偏差。

    ``unexpected_spend`` 是最危险的结论（可能有人在替你花钱/记错账），
    所以它单独一个分支，并且**不**自动调整账本。
    """
    if previous is None or current is None:
        return {"verdict": "unknown", "delta": None, "expected": None,
                "detail": "缺少余额读数"}
    expected = int(previous) - int(expected_spend)
    delta = int(current) - expected
    if abs(delta) <= int(tolerance):
        verdict = "ok"
    elif delta < 0:
        verdict = "unexpected_spend"
    else:
        verdict = "unexpected_gain"
    return {
        "verdict": verdict,
        "delta": delta,
        "expected": expected,
        "detail": f"上次 {previous} − 花费 {expected_spend} = {expected}，实际 {current}（差 {delta:+d}）",
    }


def format_wan(value: Optional[int]) -> str:
    """金币数按"万"缩写，日志里比 7 位数字好读。"""
    if value is None:
        return "-"
    v = int(value)
    if abs(v) >= 10_000:
        return f"{v / 10_000:.1f}万"
    return str(v)


def format_profit_report(summary: dict[str, Any], *, limit: int = 3) -> str:
    """一局结束时贴进日志的紧凑收益报告。"""
    net = summary.get("net")
    if net is None and "total_net" in summary:
        net = summary["total_net"]
    wins = summary.get("wins")
    matches = summary.get("matches")
    parts = [f"本局净收益 {format_wan(net)}"]
    if matches is not None:
        rate = summary.get("win_rate")
        parts.append(f"累计 {matches} 局" + (f" · 胜率 {rate}" if rate is not None else ""))
    if wins is not None and matches:
        parts.append(f"胜 {wins}")
    detail = summary.get("detail") or []
    for line in list(detail)[:limit]:
        parts.append(str(line))
    conflicts = summary.get("conflicts") or []
    if conflicts:
        parts.append("对账冲突 " + "; ".join(map(str, conflicts[:limit])))
    return " | ".join(parts)


__all__ = [
    "SettlementInfo", "resolve_settlement", "belongs_to_current_match",
    "reconcile_lobby_balance", "format_wan", "format_profit_report", "MONEY_KEYS",
]
