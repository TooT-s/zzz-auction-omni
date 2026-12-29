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

import re
from dataclasses import dataclass, field
from typing import Any, Optional

MONEY_KEYS = ("clue_spend", "final_bid", "box_value", "dividend", "net", "entry_fee")

# 结算面板的标签 → 字段。真机 2026-12-29 19:51（BID LOST 页）原文：
#   获拍者 limbo / 盲盒价值 3,900 / 获拍者花费 223,600 / 获拍者收益 -219,200 / 2P / 3P
SETTLE_LABELS: dict[str, tuple[str, ...]] = {
    "box_value": ("盲盒价值",),
    "winner_spend": ("获拍者花费", "获拍花费", "成交价"),
    "winner_net": ("获拍者收益", "获拍收益"),
}
WIN_WORDS = ("BID WIN", "获拍成功", "WINNER")
LOSE_WORDS = ("BID LOST", "获拍失败", "未获拍", "LOST")
_MONEY_RE = re.compile(r"-?\d[\d,，]{2,}")


def _parse_money(text: str) -> Optional[int]:
    """从一行 OCR 里取第一个金额。取不到返回 None——不拿 0 冒充。"""
    if not text:
        return None
    match = _MONEY_RE.search(str(text).replace("，", ","))
    if not match:
        return None
    try:
        return int(match.group(0).replace(",", ""))
    except ValueError:
        return None


def parse_settlement_rows(rows: Any) -> dict[str, Any]:
    """从结算面板的 OCR 行里读出 盲盒价值 / 获拍者花费 / 获拍者收益 / 胜负。

    只做"标签下一行就是值"这一种对齐（行内同值也行）；读不到一律 ``None``，
    由调用方决定是否记 ``None``。**不推测**：没了就是没读到。
    """
    seq: list[tuple[str, Optional[int]]] = []
    for row in rows or ():
        text = str(getattr(row, "text", "") or "").strip()
        if text:
            seq.append((text, _parse_money(text)))
    out: dict[str, Any] = {
        "won": None,
        "box_value": None,
        "winner_spend": None,
        "winner_net": None,
        "texts": [t for t, _ in seq][:20],
    }
    joined = "".join(t for t, _ in seq).upper()
    if any(word in joined for word in WIN_WORDS):
        out["won"] = True
    elif any(word in joined for word in LOSE_WORDS):
        out["won"] = False
    for key, labels in SETTLE_LABELS.items():
        for index, (text, number) in enumerate(seq):
            if not any(label in text for label in labels):
                continue
            if number is not None:
                out[key] = number
                break
            for _text, following in seq[index + 1:index + 4]:
                if following is not None:
                    out[key] = following
                    break
            break
    return out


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


_BALANCE_TEXT = re.compile(r"^\d{5,9}$")


def _row_fields(row: Any) -> tuple[str, int, int]:
    """统一取 ``(text, x, y)``：真机是 ``OcrRow`` 数据类，回放里是 dict。"""
    if isinstance(row, dict):
        text = str(row.get("text") or "")
        return text, int(row.get("x") or 0), int(row.get("y") or 0)
    return str(getattr(row, "text", "") or ""), int(getattr(row, "x", 0) or 0), int(getattr(row, "y", 0) or 0)


def balance_from_rows(rows: Iterable[Any]) -> Optional[int]:
    """从整屏 OCR 行里挑余额：优先"靠上且靠右"的那个长数字。

    真机事故（2026-12-29 06:41）：大厅右上角余额被读成 ``05234850``（带前导 0、
    没有千分位），而 ROI 版 ``ROI_LOBBY_BALANCE`` 落在了数字左边，于是
    ``balance=None`` → ``classify`` 报"余额不可读" → 整条指令停在大厅。

    这里的判据只有形状与位置：4~9 位纯数字（允许前导 0），按 ``(y 升序, x 降序)``
    取第一个。认不出来就返回 ``None``——宁可没有余额，也不许拿 ``252750`` 这种
    收益数字冒充余额（它离右上角更远，但确实长得一样）。
    """
    best: Optional[tuple[int, int, int]] = None   # (y, -x, value)
    for row in rows or ():
        text, x, y = _row_fields(row)
        compact = text.replace(" ", "").replace(",", "")
        if not _BALANCE_TEXT.match(compact):
            continue
        value = int(compact)
        if value <= 0:
            continue
        key = (y, -x, value)
        if best is None or key[:2] < best[:2]:
            best = key
    return None if best is None else best[2]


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


def panel_is_credible(
    box_value: Any,
    winner_spend: Any,
    *,
    min_value: int = 1000,
    ratio: int = 10,
) -> bool:
    """面板读数像不像一个**真结算**，而不是动画中间帧。

    真机 21:01 那局的结算页只存在了 2 秒，「等两帧指纹相同」等于永远读不到，
    平白丢掉 12/14 局的结算；可第一帧又可能是中间值（20:21 记成 243）。
    折中判据（全部是算术，不猜语义）：

    - 箱值必须是 ≥ ``min_value`` 的正整数（整箱底价 60 万量级，几百块必是中间帧）；
    - 花费缺读时只看箱值；
    - 两者都有时，箱值不能比花费小一个数量级以上（``box * ratio >= spend``）。
    """

    if not isinstance(box_value, int) or box_value < min_value:
        return False
    if winner_spend is None:
        return True
    if not isinstance(winner_spend, int) or winner_spend < min_value:
        return False
    return box_value * ratio >= winner_spend


def settlement_signature(rows: Any) -> str:
    """结算面板的「当前读数指纹」：动画每帧都在变，指纹相同才说明停住了。

    真机 20:23 一局里，盲盒价值是 1,350 → 2,500 → 284,100 一路跳出来的；
    读早了拿到的是中间值（上一版就记成 243 / 2,500）。这里只取面板三行 + 数字。
    """
    words = [w for v in SETTLE_LABELS.values()
             for w in ((v,) if isinstance(v, str) else tuple(v))]
    parts: list[str] = []
    for row in rows or ():
        text = getattr(row, "text", None) or str(row)
        if not text:
            continue
        if any(word in text for word in words) or _MONEY_RE.search(text):
            parts.append(text.strip())
    return "|".join(parts[-8:])


__all__ = [
    "SettlementInfo", "resolve_settlement", "belongs_to_current_match",
    "reconcile_lobby_balance", "format_wan", "format_profit_report", "MONEY_KEYS",
    "parse_settlement_rows", "SETTLE_LABELS", "settlement_signature", "panel_is_credible",
]
