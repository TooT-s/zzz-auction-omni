"""OCR-first perception helpers for the OneDragon adapter (real-data tested).

Input is a list of OCR text rows (text + screen coordinates) produced by
OneDragon's ONNX OCR.  Functions here are pure and unit-tested against OCR
outputs captured from 15 real auction screenshots:

  * classify_phase(rows)      -> LOBBY / MATCH_READY / VENUE_LOCKED /
                                 CHARACTER_SELECT / CLUE_BUY / PUBLIC_CLUE /
                                 CLUE_AUCTION / FINAL_BID / SETTLEMENT / UNKNOWN
                                 + panel overlay flag + settlement won flag
  * parse_final_fields(rows)  -> ref_min/ref_max, spent, balance, highest,
                                 my_pending_bid, remaining_bids, leading, round
  * build_observation_payload -> payload dict accepted by OneDragonBridge

Design rules:
  * never guess a missing field: absent OCR text -> None
  * a panel overlay ("记录"/"表格") on FINAL_BID is flagged and the bridge
    refuses to trade (screen is covered by the clue panel)
  * board/clue recognition is NOT reconstructed here (that needs the CV layer);
    Phase 2 fills board/clues into the payload via the vision adapter.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Optional

from .config import OmniConfig


@dataclass
class OcrRow:
    text: str
    x: int = 0
    y: int = 0
    # 宽高只在"要拿这个框去点击"时才需要（导航层用），缺失时当 0。
    w: int = 0
    h: int = 0


def rows_from_ocr_map(ocr_map: dict) -> list[OcrRow]:
    """Convert OneDragon ``ocr.run_ocr`` output ({text: MatchResultList}) to rows."""
    rows: list[OcrRow] = []
    for text, matches in (ocr_map or {}).items():
        x = y = 0
        try:
            for m in matches:  # MatchResultList is iterable
                x = int(getattr(m, "x", 0) or 0)
                y = int(getattr(m, "y", 0) or 0)
                w = int(getattr(m, "w", 0) or 0)
                h = int(getattr(m, "h", 0) or 0)
                break
        except Exception:
            x = y = w = h = 0
        t = str(text).strip()
        if t:
            rows.append(OcrRow(t, x, y, w, h))
    return sorted(rows, key=lambda r: (r.y, r.x))


def rows_from_dicts(items: Iterable[dict[str, Any]]) -> list[OcrRow]:
    return sorted((OcrRow(str(d.get("text", "")).strip(), int(d.get("x", 0) or 0), int(d.get("y", 0) or 0))
                   for d in items if str(d.get("text", "")).strip()), key=lambda r: (r.y, r.x))


def _texts(rows: Iterable[OcrRow]) -> list[str]:
    return [r.text for r in rows]


def _joined(rows: Iterable[OcrRow]) -> str:
    return " ".join(_texts(rows))


def _round_from_texts(texts: list[str]) -> Optional[int]:
    for t in texts:
        m = re.search(r"第\s*(\d+)\s*回合", t)
        if m:
            try:
                return int(m.group(1))
            except ValueError:
                pass
    return None


# ---------------------------------------------------------------------------
# Phase classification
# ---------------------------------------------------------------------------
def classify_phase(rows: Iterable[OcrRow]) -> dict[str, Any]:
    texts = _texts(rows)
    joined = " ".join(texts)

    def has(*words: str) -> bool:
        return any(w in joined for w in words)

    panel = "clue_panel" if ({"记录", "表格"} <= set(texts)) else None

    # settlement first (it also shows "获拍者/盲盒价值")
    won = has("满载而归", "BID WON")
    lost = has("焉知非福", "BID LOST", "D IOST", "盲盒价值", "获拍者")
    if won or lost:
        return {"phase": "SETTLEMENT", "won": bool(won), "panel": None,
                "round_num": _round_from_texts(texts), "confidence": "high"}

    if has("匹配成功"):
        return {"phase": "MATCH_READY", "panel": None, "round_num": None, "confidence": "high"}
    if has("未满足解锁条件"):
        return {"phase": "VENUE_LOCKED", "panel": None, "round_num": None, "confidence": "high"}
    if has("角色选择") and has("确定"):
        return {"phase": "CHARACTER_SELECT", "panel": None, "round_num": None, "confidence": "high"}

    if has("最终拍卖", "出价阶段"):
        return {"phase": "FINAL_BID", "panel": panel, "round_num": _round_from_texts(texts) or 4,
                "confidence": "low" if panel else "high"}
    if has("线索拍卖"):
        return {"phase": "CLUE_AUCTION", "panel": panel, "round_num": _round_from_texts(texts),
                "confidence": "high"}
    if has("公共线索"):
        return {"phase": "PUBLIC_CLUE", "panel": panel, "round_num": _round_from_texts(texts),
                "confidence": "high"}
    if has("线索购买"):
        return {"phase": "CLUE_BUY", "panel": panel, "round_num": _round_from_texts(texts),
                "confidence": "high"}

    if has("拍卖大亨") and (has("匹配") or has("入场费", "推荐本金")):
        return {"phase": "LOBBY", "panel": None, "round_num": None, "confidence": "high"}

    return {"phase": "UNKNOWN", "panel": panel, "round_num": _round_from_texts(texts),
            "confidence": "low"}


# ---------------------------------------------------------------------------
# Final-auction numeric fields
# ---------------------------------------------------------------------------
_RANGE_RE = re.compile(r"(\d[\d,]{2,})\s*[~～]\s*(\d[\d,]{2,})")
_MY_BID_RE = re.compile(r"我的出价\s*[:：]?\s*(\d[\d,]*)")
_BIDS_LEFT_RE = re.compile(r"可出价次数\s*[:：]?\s*(\d+)")
_BALANCE_RE = re.compile(r"^\d{6,10}$")
_NUMERIC_RE = re.compile(r"^\d[\d,]*$")


def _to_int(text: str) -> Optional[int]:
    t = str(text or "").strip().replace(",", "")
    if not t.isdigit():
        return None
    try:
        return int(t)
    except ValueError:
        return None


def _pure_number(text: str) -> Optional[int]:
    t = str(text or "").strip()
    if not _NUMERIC_RE.match(t) or "," in t and len(t.replace(",", "")) < 4:
        return None
    return _to_int(t)


def _nearest_number(rows: list[OcrRow], label: str, max_dy: int = 70) -> Optional[int]:
    labels = [r for r in rows if label in r.text]
    best: Optional[tuple[int, int]] = None
    for lab in labels:
        for r in rows:
            if r is lab:
                continue
            val = _pure_number(r.text)
            if val is None:
                continue
            dy = abs((r.y or 0) - (lab.y or 0)) if (r.y or lab.y) else 10 ** 9
            if dy <= max_dy and (best is None or dy < best[0]):
                best = (dy, val)
    return None if best is None else best[1]


def _first_number_below(rows: list[OcrRow], label: str, max_dy: int = 95) -> Optional[int]:
    labels = [r for r in rows if label.lower() in r.text.lower()]
    best: Optional[tuple[int, int]] = None
    for lab in labels:
        for r in rows:
            if r is lab:
                continue
            val = _pure_number(r.text)
            if val is None:
                continue
            dy = (r.y or 0) - (lab.y or 0)
            if -12 <= dy <= max_dy and (best is None or dy < best[0]):
                best = (dy, val)
    return None if best is None else best[1]


def parse_final_fields(rows: Iterable[OcrRow]) -> dict[str, Any]:
    rows = list(rows)
    joined = _joined(rows)
    ref_min = ref_max = None
    m = _RANGE_RE.search(joined)
    if m:
        ref_min = _to_int(m.group(1))
        ref_max = _to_int(m.group(2))

    balance = None
    for r in rows:
        if (r.y or 0) > 140:
            continue
        if _BALANCE_RE.match(r.text.replace(",", "")):
            v = _to_int(r.text)
            if v is not None and v >= 100_000:
                balance = v
                break

    my_bid = None
    m = _MY_BID_RE.search(joined)
    if m:
        my_bid = _to_int(m.group(1))
    if my_bid is None:
        my_bid = _nearest_number(rows, "我的出价", max_dy=70)

    remaining = None
    m = _BIDS_LEFT_RE.search(joined)
    if m:
        try:
            remaining = int(m.group(1))
        except ValueError:
            remaining = None
    if remaining is None:
        remaining = _nearest_number(rows, "可出价次数", max_dy=55)

    spent = _nearest_number(rows, "本局投入", max_dy=55)
    highest = _first_number_below(rows, "1st", max_dy=95)
    if highest is None:
        highest = _first_number_below(rows, "1ST", max_dy=95)

    round_num = _round_from_texts(_texts(rows)) or 4
    leading = bool(my_bid is not None and highest is not None and my_bid >= highest and highest > 0)

    return {
        "ref_min": ref_min, "ref_max": ref_max, "spent": spent, "balance": balance,
        "current_highest": highest, "my_pending_bid": my_bid,
        "remaining_bids": remaining, "leading": leading, "round_num": round_num,
        "seconds_left": None,  # countdown is rendered in a small ring; not OCR'd here
    }


# ---------------------------------------------------------------------------
# Payload builder
# ---------------------------------------------------------------------------
def build_observation_payload(rows: Iterable[OcrRow], cfg: OmniConfig, *,
                              match_id: str = "live", phase_info: Optional[dict[str, Any]] = None,
                              board: Optional[list[dict[str, Any]]] = None,
                              clues: Optional[list[dict[str, Any]]] = None,
                              clue_cards: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    rows = list(rows)
    info = phase_info or classify_phase(rows)
    phase = info["phase"]
    payload: dict[str, Any] = {
        "match_id": match_id, "phase": phase, "panel": info.get("panel"),
        "round_num": info.get("round_num") or (4 if phase == "FINAL_BID" else 1),
        "board": board or [], "clues": clues or [], "clue_cards": clue_cards or [],
    }
    if phase == "FINAL_BID":
        f = parse_final_fields(rows)
        payload.update({
            "seconds_left": f["seconds_left"], "balance": f["balance"], "spent": f["spent"] or 0,
            "current_highest": f["current_highest"], "remaining_bids": f["remaining_bids"],
            "leading": f["leading"], "ref_min": f["ref_min"], "ref_max": f["ref_max"],
            "user_hard_cap": int(cfg.max_final_bid_cap or 0),
            "phase_confidence": info.get("confidence"),
        })
    elif phase == "SETTLEMENT":
        payload["won"] = info.get("won")
    return payload


# ---------------------------------------------------------------------------
# Countdown (design doc §5.5 timing)
# ---------------------------------------------------------------------------
# The phase ring is drawn at the top centre.  Our own ROI constant is the same
# rectangle auction_afk reads with ``_ocr_single_line`` (910,20)-(1010,100) on
# 1920x1080; that project parses "1-2 digits, 0..60" out of the line text, so
# the same rule is applied here instead of inventing a new one.
_COUNTDOWN_RE = re.compile(r"(?<!\d)(\d{1,2})(?!\d)")


def parse_countdown_seconds(raw_text: Any) -> Optional[int]:
    """从一行文字里取倒计时秒数；取不到/超范围返回 None（绝不猜 0）。"""
    m = _COUNTDOWN_RE.search(str(raw_text or "").strip())
    if m is None:
        return None
    try:
        value = int(m.group(1))
    except ValueError:  # pragma: no cover - 正则已限定数字
        return None
    return value if 0 <= value <= 60 else None


def countdown_from_rows(
    rows: Iterable[OcrRow],
    roi: tuple[int, int, int, int] = (910, 20, 1010, 100),
    image_size: tuple[int, int] = (1920, 1080),
    tolerance: int = 8,
) -> Optional[int]:
    """在倒计时 ROI 内找数字。

    ``image_size`` 是**实际截图**的 (w, h)：OneDragon 的 OCR 坐标在图像像素空间，
    而 ROI 是 1920x1080 基准，所以先把行坐标按比例折算回基准再比较。
    ROI 内有多行时取离 ROI 中心最近的一条——同一个数字有时会被切成两段。
    图像尺寸非法时返回 None，不做除法。
    """
    try:
        width, height = int(image_size[0]), int(image_size[1])
    except (TypeError, IndexError, ValueError):
        return None
    if width <= 0 or height <= 0:
        return None
    x1, y1, x2, y2 = roi
    cx, cy = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    best: Optional[tuple[float, int]] = None
    for row in rows or ():
        gx = float(getattr(row, "x", 0) or 0) * 1920.0 / width
        gy = float(getattr(row, "y", 0) or 0) * 1080.0 / height
        if not (x1 - tolerance <= gx <= x2 + tolerance):
            continue
        if not (y1 - tolerance <= gy <= y2 + tolerance):
            continue
        value = parse_countdown_seconds(getattr(row, "text", ""))
        if value is None:
            continue
        distance = (gx - cx) ** 2 + (gy - cy) ** 2
        if best is None or distance < best[0]:
            best = (distance, value)
    return None if best is None else best[1]
