"""大厅层：选场、选房、进房。

自动化程度的关键取舍：**进哪个房间**是整轮里唯一"可选而不可逆"的决定（进去了
要么等到开局，要么白耗时间）。所以这里的策略是保守的：

1. 只在大厅确认到**场次**（大众/新贵/富豪）之后才比较房间；
2. 房间的期望收益用"起拍价 × 保守倍率 − 入场费 − 预估竞争溢价"，只要算不出
   正的下界就不进（返回 ``None`` + 理由），而不是"随便挑一个进去看看"；
3. 所有数字都来自 OCR，读不到就记 unknown，**绝不填默认值冒充读到了**。

这一层不点击、不截图，纯函数，可单测。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional, Sequence

from . import const

_NUM_RE = re.compile(r"(\d[\d,，.]*)")
_ROOM_HINTS = ("拍卖会", "房间", "房间号", "起拍", "席位", "剩余")


def row_text(row: Any) -> str:
    """取一行 OCR 的文字，**两种行结构都认**。

    真机教训（2026-12-29 05:56）：`_capture` 传进来的是 `engine.onedragon_vision.OcrRow`
    数据类，而这里当初按 `dict` 写成了 `row.get("text")`，于是第一帧大厅就
    `AttributeError: 'OcrRow' object has no attribute 'get'`，整轮直接失败。
    兼容层就放在这一个函数里：以后有第三种行结构，也只改这里。
    """
    if isinstance(row, dict):
        return str(row.get("raw") or row.get("text") or "")
    return str(getattr(row, "text", "") or "")


def _to_int(text: str) -> Optional[int]:
    digits = re.sub(r"[^\d]", "", text or "")
    if not digits:
        return None
    try:
        return int(digits)
    except ValueError:
        return None


@dataclass(frozen=True)
class LobbyRoom:
    """一个房间卡片。``start_bid`` 是起拍价，``prize_hint`` 是可见奖池提示（可空）。"""

    index: int
    label: str = ""
    start_bid: Optional[int] = None
    prize_hint: Optional[int] = None
    seats_left: Optional[int] = None
    evidence: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "label": self.label,
            "start_bid": self.start_bid,
            "prize_hint": self.prize_hint,
            "seats_left": self.seats_left,
        }


@dataclass(frozen=True)
class LobbyState:
    arena: str
    rooms: tuple[LobbyRoom, ...] = ()
    balance: Optional[int] = None
    can_enter: bool = False
    evidence: tuple[str, ...] = field(default_factory=tuple)

    def as_payload(self) -> dict[str, Any]:
        return {
            "arena": self.arena,
            "rooms": [r.as_payload() for r in self.rooms],
            "balance": self.balance,
            "can_enter": self.can_enter,
        }


def detect_arena(rows: Iterable[dict[str, Any]]) -> str:
    """从 OCR 行里认出场次。认不出就返回 ``"unknown"``（不是猜一个）。"""
    for row in rows:
        text = row_text(row)
        for alias, arena in const.ARENA_ALIASES.items():
            if alias and alias in text:
                return arena
    return "unknown"


def parse_rooms(rows: Sequence[dict[str, Any]], *, arena: str = "unknown") -> tuple[LobbyRoom, ...]:
    """把 OCR 行聚成房间列表。

    判据刻意简单：一行里出现数字且带房间类关键词，就算一张卡片；
    同一行的多个数字里，最大者作起拍价（房间号通常更短）。这条规则会误判，
    所以每个房间都保留 ``evidence`` 原文，方便人工复核与后续调阈值。
    """
    rooms: list[LobbyRoom] = []
    for row in rows:
        text = row_text(row).strip()
        if not text:
            continue
        if not any(h in text for h in _ROOM_HINTS):
            continue
        numbers = [_to_int(m.group(1)) for m in _NUM_RE.finditer(text)]
        numbers = [n for n in numbers if n is not None and n >= 1000]
        if not numbers:
            continue
        start_bid = max(numbers)
        seats = None
        # 「剩余 2 席」「剩2席」「还有 3 个位置」都要能读出来
        m = re.search(r"(?:剩余|剩|还有)\s*(\d+)", text)
        if m:
            seats = int(m.group(1))
        rooms.append(
            LobbyRoom(
                index=len(rooms),
                label=text[:24],
                start_bid=start_bid,
                seats_left=seats,
                evidence=(text,),
            )
        )
    return tuple(rooms)


def probe_lobby(rows: Sequence[dict[str, Any]]) -> LobbyState:
    arena = detect_arena(rows)
    rooms = parse_rooms(rows, arena=arena)
    balance = None
    for row in rows:
        text = row_text(row)
        if "余额" in text or "硬币" in text:
            nums = [_to_int(m.group(1)) for m in _NUM_RE.finditer(text)]
            nums = [n for n in nums if n is not None]
            if nums:
                balance = max(nums)
                break
    can_enter = any("进入" in row_text(r) for r in rows)
    return LobbyState(arena=arena, rooms=rooms, balance=balance, can_enter=can_enter)


def expected_margin(
    room: LobbyRoom,
    *,
    unit_value: int,
    seats: int = 4,
    competition: float = 1.35,
    discount: float = 0.72,
) -> Optional[int]:
    """房间的**保守**期望毛利（硬币）。

    模型：``毛利 = 可见价值下界 − 起拍价 × 竞争溢价 − 入场费``。
    ``competition`` 默认 1.35（同业通常把价格顶到价值的 1.2~1.5 倍），
    ``discount`` 与 ``board.visible_floor_value`` 一致，都是刻意低估。
    任何一项读不到就返回 ``None``：算不出来就不该进去。
    """
    if room.start_bid is None or unit_value <= 0:
        return None
    gross = unit_value * discount * seats
    cost = room.start_bid * competition + const.ARENA_ENTRY_FEES.get("public", 0)
    return int(round(gross - cost))


def select_room(
    state: LobbyState,
    *,
    available: Optional[int] = None,
    unit_value: int = 0,
    min_margin: int = 0,
    seats: int = 4,
) -> tuple[Optional[LobbyRoom], str]:
    """挑一个**下界为正**且买得起的房间；挑不到返回 ``(None, 理由)``。"""
    if state.arena == "unknown":
        return None, "场次未确认（OCR 没读到大众/新贵/富豪），不自动进房"
    if not state.rooms:
        return None, "没有解析到任何房间卡片"
    pool = available if available is not None else state.balance
    best: tuple[int, LobbyRoom] | None = None
    reasons: list[str] = []
    for room in state.rooms:
        if pool is not None and room.start_bid is not None and room.start_bid > pool:
            reasons.append(f"#{room.index} 起拍 {room.start_bid} > 可用 {pool}")
            continue
        if room.seats_left is not None and room.seats_left <= 0:
            reasons.append(f"#{room.index} 无空位")
            continue
        margin = expected_margin(room, unit_value=unit_value, seats=seats)
        if margin is None:
            reasons.append(f"#{room.index} 起拍价读不到")
            continue
        if margin < min_margin:
            reasons.append(f"#{room.index} 毛利下界 {margin} < 门槛 {min_margin}")
            continue
        if best is None or margin > best[0]:
            best = (margin, room)
    if best is None:
        return None, "; ".join(reasons[:4]) or "没有满足条件的房间"
    return best[1], f"选中 #{best[1].index}，毛利下界 {best[0]}"


# ─── 场次卡（真机 2026-12-29 15:42 实测）────────────────────────────────
# 大厅是**三张场次卡横排**，不是房间列表：
#   大众场 入场费 0        推荐本金 300,000
#   新贵场 入场费 50,000   推荐本金 4,000,000
#   富豪场 入场费 100,000  推荐本金 8,000,000
# 旧实现把「含数字 + 房间类关键词」的行当房间卡片，于是 rooms 恒为空；
# 更要命的是 `detect_arena` 按行序取第一个命中的别名，三张卡同时可见时
# **永远返回大众场**，跟玩家实际选中的是哪张毫无关系。
ARENA_CARD_NAMES: dict[str, str] = {"大众场": "public", "新贵场": "upstart", "富豪场": "tycoon"}
_CARD_FEE_HINT = "入场费"
_CARD_BANK_HINT = "推荐本金"


@dataclass(frozen=True)
class ArenaCard:
    """一张场次卡。``cx``/``name_y`` 是场名文字的中心，可直接当点击点。"""

    arena: str
    label: str
    fee: Optional[int] = None
    bankroll: Optional[int] = None
    cx: int = 0
    name_y: int = 0
    evidence: tuple[str, ...] = ()

    def as_payload(self) -> dict[str, Any]:
        return {
            "arena": self.arena,
            "label": self.label,
            "fee": self.fee,
            "bankroll": self.bankroll,
            "cx": self.cx,
            "name_y": self.name_y,
        }


def _row_text_xy(row: Any) -> tuple[str, int, int]:
    """``(text, x, y)``：真机是 ``OcrRow``，回放是 dict。"""
    if isinstance(row, dict):
        text = str(row.get("text") or row.get("raw") or "")
        return text, int(row.get("x") or 0), int(row.get("y") or 0)
    return (str(getattr(row, "text", "") or ""),
            int(getattr(row, "x", 0) or 0),
            int(getattr(row, "y", 0) or 0))


def read_arena_cards(rows: Sequence[Any]) -> tuple[ArenaCard, ...]:
    """把三张场次卡读成 ``ArenaCard``。读不全就返回读到的部分，绝不补默认值。

    归属规则：数字行归到**横向最近**的场名所在列；同一列里按 y 排序，
    先出现的数字是「入场费」，后一个是「推荐本金」（与真机布局一致）。
    """
    names: list[tuple[str, str, int, int]] = []
    for row in rows or ():
        text, x, y = _row_text_xy(row)
        compact = text.replace(" ", "")
        for label, arena in ARENA_CARD_NAMES.items():
            if compact == label or compact.startswith(label):
                names.append((arena, label, x, y))
                break
    if not names:
        return ()
    numbers: list[tuple[int, int, int]] = []       # (value, x, y)
    for row in rows or ():
        text, x, y = _row_text_xy(row)
        compact = text.replace(" ", "")
        digits = re.sub(r"[^\d]", "", compact)
        if not digits or len(digits) < 3:
            continue
        value = _to_int(compact)
        if value is None:
            continue
        numbers.append((value, x, y))

    cards: list[ArenaCard] = []
    for arena, label, nx, ny in names:
        column = [n for n in numbers if abs(n[1] - nx) <= 140]
        below = sorted((n for n in column if n[2] >= ny), key=lambda n: n[2])
        fee = below[0][0] if below else None
        bankroll = below[1][0] if len(below) > 1 else None
        evidence = tuple(text for text in [label])
        cards.append(ArenaCard(arena=arena, label=label, fee=fee, bankroll=bankroll,
                               cx=nx, name_y=ny, evidence=evidence))
    return tuple(cards)


def pick_arena_card(cards: Sequence[ArenaCard], arena: str) -> Optional[ArenaCard]:
    """按配置取目标场次卡；没有这张卡就返回 ``None``（不猜）。"""
    want = const.canonical_arena(arena)
    for card in cards or ():
        if card.arena == want:
            return card
    return None


def arena_from_fee(cards: Sequence[ArenaCard]) -> str:
    """用**入场费大小关系**反推场次：三张卡里费最低=大众、最高=富豪。

    这是交叉校验用的旁证：文字场名可以被遮挡，但三档费率同时可见时排序稳定。
    读不到三档就返回 ``"unknown"``。
    """
    pairs = [(c.fee, c.arena) for c in cards or () if c.fee is not None]
    if len(pairs) < 3:
        return "unknown"
    pairs.sort()
    return pairs[0][1]


__all__ = [
    "LobbyRoom", "LobbyState", "detect_arena", "parse_rooms", "probe_lobby", "row_text",
    "expected_margin", "select_room", "ArenaCard", "read_arena_cards", "pick_arena_card",
    "arena_from_fee", "ARENA_CARD_NAMES",
]
