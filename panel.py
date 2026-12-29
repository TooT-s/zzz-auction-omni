"""拍卖面板的文本驱动交互：线索购买 / 最终出价。

为什么不用固定 ROI：真机 2026-12-29 13:13 的截图里，三张线索卡的「购买 6,000」
在卡内右下，而卡片高度随文案变化；最终拍卖的动作条按钮也会因「最低出价」是否
可用而位移。所以这里只做一件事——**从 OCR 行里找按钮**，返回点击点，坐标由
OCR 框现算，不写死。

纯函数、无副作用：全部逻辑只吃 ``rows``（一条龙 OCR 行，带 ``.text/.x/.y``），
所以能在测试里用假行驱动整条链路。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

# 「6,000」「1000000」「1,234,567」
_AMOUNT_RE = re.compile(r"\d{1,3}(?:,\d{3})+|\d{3,}")
# 「6.5万」「100万」
_WAN_RE = re.compile(r"(\d+(?:\.\d+)?)\s*万")
# 「+100K」「+20K」「+1M」「+500,000」
_PLUS_RE = re.compile(r"^\s*\+\s*(\d+(?:[.,]\d+)?)\s*([KkMm万])?\s*$")
# 「11,250 ~ 65,700」「11250~65700」
_RANGE_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*[~〜-]\s*(\d[\d,]*(?:\.\d+)?)")

# 真机（2026-12-29 16:34 线索拍卖页）：卡内按钮是「竞价」，不是「购买」。
# 旧表只有「购买/出价」，于是每轮 clue_cards 全是空表、一张都不买、本局投入 0。
BUY_TEXTS = ("购买", "立即购买", "购买线索", "竞价", "出价")
# 「读得到这张卡但不能买」的文案：已购/已售/已公示/已获得。真机线索卡是三态，
# 只按 `startswith("购买")` 判会同时犯两个错：把已买过的卡当可买（重复花钱），
# 以及把「已购买 6,000」这种行整卡丢掉（候选池空 → clue_none 一片）。
SOLD_TEXTS = ("已购买", "已购", "已售", "已获得", "已公示", "无法购买", "已竞价", "已拍")
CONFIRM_TEXTS = ("确认出价", "确认并出价", "确认")
MIN_BID_TEXTS = ("最低出价", "最小加价")


@dataclass(frozen=True)
class Button:
    """一个可点的文字按钮。``point`` 是 OCR 框中心（1080p 基准之外的原图坐标）。"""

    text: str
    point: tuple[int, int]
    x: int
    y: int

    def as_payload(self) -> dict[str, Any]:
        return {"text": self.text, "x": self.x, "y": self.y}


def row_text(row: Any) -> str:
    return str(getattr(row, "text", "") or "").strip()


def _x(row: Any) -> int:
    return int(getattr(row, "x", 0) or 0)


def _y(row: Any) -> int:
    return int(getattr(row, "y", 0) or 0)


def _w(row: Any) -> int:
    return int(getattr(row, "w", 0) or getattr(row, "width", 0) or 0)


def _h(row: Any) -> int:
    return int(getattr(row, "h", 0) or getattr(row, "height", 0) or 0)


def _center(row: Any) -> tuple[int, int]:
    return (_x(row) + max(1, _w(row)) // 2, _y(row) + max(1, _h(row)) // 2)


def parse_amount(text: str) -> Optional[int]:
    """从一段文本里取钱数：优先带千分位的，其次「万」，最后裸数字。"""
    if not text:
        return None
    wan = _WAN_RE.search(text)
    if wan is not None:
        try:
            return int(round(float(wan.group(1)) * 10000))
        except ValueError:  # pragma: no cover - 正则已保证是数字
            return None
    hit = _AMOUNT_RE.search(text)
    if hit is None:
        return None
    try:
        return int(hit.group(0).replace(",", ""))
    except ValueError:  # pragma: no cover
        return None


def parse_plus(text: str) -> Optional[int]:
    """「+100K」这类加价档位 → 绝对增量。"""
    hit = _PLUS_RE.match(text or "")
    if hit is None:
        return None
    try:
        value = float(hit.group(1).replace(",", ""))
    except ValueError:  # pragma: no cover
        return None
    unit = (hit.group(2) or "").upper()
    if unit == "K":
        value *= 1000
    elif unit == "M":
        value *= 1_000_000
    elif unit == "万":
        value *= 10_000
    return int(round(value))


def buttons(rows: Iterable[Any], texts: tuple[str, ...]) -> list[Button]:
    """文本完全等于 ``texts`` 任一者的行 → Button，按 y 升序（上→下）。"""
    out: list[Button] = []
    for row in rows or ():
        text = row_text(row)
        if text in texts:
            out.append(Button(text=text, point=_center(row), x=_x(row), y=_y(row)))
    out.sort(key=lambda b: (b.y, b.x))
    return out


def _nearest_amount(rows: list[Any], anchor: Any, *, max_dy: int = 90) -> Optional[int]:
    """在锚点行附近找钱数：优先同一行右侧，其次正下方 ``max_dy`` 内最近的。"""
    ax, ay = _x(anchor), _y(anchor)
    same_row: list[tuple[int, int]] = []
    below: list[tuple[int, int]] = []
    for row in rows:
        if row is anchor:
            continue
        amount = parse_amount(row_text(row))
        if amount is None:
            continue
        dy = _y(row) - ay
        if abs(dy) <= 24:
            same_row.append((abs(_x(row) - ax), amount))
        elif 0 < dy <= max_dy:
            below.append((dy, amount))
    if same_row:
        return min(same_row)[1]
    if below:
        return min(below)[1]
    return None


def _desc_above(rows: list[Any], anchor: Any, *, max_dy: int = 320) -> str:
    """卡片描述行：按钮正上方最近的一行「非价格、非按钮」长文本。

    真机 2026-12-29 16:42：单价 500/900 的线索卡，按钮行只有「竞价」两个字，
    描述在卡片上半部（「所有S级藏品的总占格数为?格。」）。只把按钮行当 card.text
    会让 score 恒为 0 → 一张都不买（本局投入一直是 0）。
    """
    bx, by = _x(anchor), _y(anchor)
    best: tuple[int, str] | None = None
    for row in rows:
        if row is anchor:
            continue
        text = row_text(row).strip()
        if len(text) < 6 or parse_amount(text) is not None and len(text) <= 8:
            continue
        if any(text.startswith(p) for p in BUY_TEXTS) or any(t in text for t in SOLD_TEXTS):
            continue
        dy = by - _y(row)
        if 8 <= dy <= max_dy and abs(_x(row) - bx) <= 620:
            if best is None or dy < best[0]:
                best = (dy, text)
    return best[1] if best else ""


def parse_reference_estimate(rows: Iterable[Any]) -> Optional[tuple[int, int]]:
    """「参考估值 11,250 ~ 65,700」→ (11250, 65700)。

    这是游戏自带的整箱估值区间，也是我们唯一能拿到的「整箱」口径：
    自己的 valuation 只看得到已翻开的 4~5 格，按 120 格线性外推会低一个数量级
    （真机 16:46：模型 low=900，游戏参考估值下沿=11,250，结果出价 255 永远拍不上）。
    """
    rows = list(rows or ())
    joined = " ".join(row_text(r) for r in rows)
    hit = _RANGE_RE.search(joined)
    if not hit:
        return None
    lo, hi = parse_amount(hit.group(1)), parse_amount(hit.group(2))
    if lo is None or hi is None or lo <= 0 or hi < lo:
        return None
    return lo, hi


def clue_cards(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """线索卡：每张卡以「购买」按钮锚定，价格取同行或上方的钱数。

    真机形态（13:13 截图）：卡内右下是 ``购买 6,000``，所以「购买」行本身就带价；
    若 OCR 把价切成单独一行，``_nearest_amount`` 会往上/下找最近的钱数。

    **必须用前缀匹配**：OCR 出来的行是「购买 6,000」而不是「购买」，
    按键名全等匹配会一张卡都找不到（这是首版真机前就踩到的坑）。
    """
    rows = list(rows or ())
    out: list[dict[str, Any]] = []
    for row in rows:
        text = row_text(row)
        sold = any(word in text for word in SOLD_TEXTS)
        if not sold and not any(text.startswith(prefix) for prefix in BUY_TEXTS):
            continue
        price = parse_amount(text)
        if price is None:
            # 「购买」与价格被 OCR 切成两行时，就近找一次；仍找不到就留 None。
            # 半径放到 120：真机卡里「购买」在卡底、价格在卡中，纵向常 >90px。
            price = _nearest_amount(rows, row, max_dy=120)
        x, y = _center(row)
        out.append({
            "point": (x, y),
            "price": price,
            "text": text,
            # 描述行才是打分依据：按钮行只有「竞价/购买」两个字，score 会恒为 0
            "desc": _desc_above(rows, row),
            "x": _x(row),
            "y": _y(row),
            "state": "sold" if sold else "available",
        })
    out.sort(key=lambda c: (int(c["y"]), int(c["x"])))
    return out


def cheapest_clue(rows: Iterable[Any]) -> Optional[dict[str, Any]]:
    """最便宜的一张**可买**线索卡；价格不可读 / 已买过的卡都不参与（不猜）。"""
    cards = [c for c in clue_cards(rows)
             if c.get("price") and c.get("state") == "available"]
    if not cards:
        return None
    return min(cards, key=lambda c: (int(c["price"]), c["y"]))


def confirm_bid_button(rows: Iterable[Any]) -> Optional[Button]:
    """「确认出价」：多个候选取最靠下的（动作条在底部）。"""
    found = buttons(rows, CONFIRM_TEXTS)
    return found[-1] if found else None


def min_bid_button(rows: Iterable[Any]) -> Optional[Button]:
    found = buttons(rows, MIN_BID_TEXTS)
    return found[-1] if found else None


def plus_buttons(rows: Iterable[Any]) -> list[Button]:
    """加价档位按钮（+20K / +100K / +1M），按增量升序。"""
    out: list[Button] = []
    for row in rows or ():
        amount = parse_plus(row_text(row))
        if amount:
            out.append(Button(text=row_text(row), point=_center(row), x=_x(row), y=_y(row)))
    out.sort(key=lambda b: (parse_plus(b.text) or 0, b.y))
    return out


def bid_panel_present(rows: Iterable[Any]) -> bool:
    return confirm_bid_button(rows) is not None
