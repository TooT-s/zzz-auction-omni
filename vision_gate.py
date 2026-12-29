"""视觉门控：先判"这一帧值不值得算"，再决定要不要跑 OCR / 盘面解析。

一条龙挂机里 CPU 不是瓶颈，**误判**才是：每帧都跑 OCR 会让状态机看到同一段
文字的微小差异，从而在两个阶段之间反复横跳。所以这里做两件廉价的事：

* :class:`FrameDiffGate` —— 把画面缩成 48x27 的灰度缩略图比较，变化不够就
  直接跳过本轮（返回"没变"），让上层沿用上一轮结论；
* :func:`quick_board_stats` —— 向量化的粗分类，只用来**筛帧**（"这帧像不像有
  盘面"），精确的逐格分类仍由 :mod:`auction_omni.board` 负责。

两者都是近似，判据写成"宁可漏一次，不要错一次"：拿不准就返回"让它去跑完整
路径"，而不是用近似值冒充精确值。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Sequence

import numpy as np

THUMB = (48, 27)          # (w, h) 缩略图尺寸
BLACK_MEAN = 6.0          # 低于此均值视为黑屏/过场


def _as_array(frame: Any) -> Optional[np.ndarray]:
    if frame is None:
        return None
    arr = frame if isinstance(frame, np.ndarray) else np.asarray(frame)
    if arr.size == 0 or arr.ndim < 2:
        return None
    return arr


def _gray_thumb(frame: np.ndarray) -> np.ndarray:
    """缩成 THUMB 的灰度图。用块均值而不是插值：更快，且对噪声不敏感。"""
    h, w = frame.shape[:2]
    th, tw = THUMB[1], THUMB[0]
    ys = np.linspace(0, h, th + 1).astype(int)
    xs = np.linspace(0, w, tw + 1).astype(int)
    gray = frame[..., :3].mean(axis=2) if frame.ndim == 3 else frame.astype(float)
    out = np.empty((th, tw), dtype=float)
    for i in range(th):
        for j in range(tw):
            block = gray[ys[i]:max(ys[i] + 1, ys[i + 1]), xs[j]:max(xs[j] + 1, xs[j + 1])]
            out[i, j] = float(block.mean()) if block.size else 0.0
    return out


class FrameDiffGate:
    """帧差门控。

    ``threshold`` 是平均绝对差（0..255）。默认 1.15 是"小于它就算没变"：
    实测这个量级能把 60fps 的静态画面全部吃掉，又不会漏掉对话框弹出。
    """

    def __init__(self, threshold: float = 1.15) -> None:
        self.threshold = float(threshold)
        self._last: Optional[np.ndarray] = None
        self._skipped = 0
        self._checked = 0

    def reset(self) -> None:
        self._last = None

    def has_changed(self, frame: Any) -> bool:
        arr = _as_array(frame)
        if arr is None:
            return True  # 读不到画面不算"没变"，必须让上层走异常路径
        thumb = _gray_thumb(arr)
        self._checked += 1
        if self._last is None or self._last.shape != thumb.shape:
            self._last = thumb
            return True
        diff = float(np.abs(thumb - self._last).mean())
        self._last = thumb
        if diff < self.threshold:
            self._skipped += 1
            return False
        return True

    @property
    def stats(self) -> dict[str, int]:
        return {"checked": self._checked, "skipped": self._skipped}


class StaleWatch:
    """连续同帧计数：决定"继续跳过 / 前置窗口 / 强制跑一次决策"。

    为什么需要它：一条龙在**游戏窗口被最小化或不在前台**时，截图走的是缓存帧，
    于是 `FrameDiffGate` 会一直返回"没变"。真机上表现为日志反复刷"画面无变化"、
    角色选择界面永远不动。三步走：

    * 前 ``refocus_after - 1`` 次同帧：照常跳过（省 OCR）；
    * 第 ``refocus_after`` 次：返回 ``"refocus"``，由上层前置游戏窗口并重置帧对照；
    * 第 ``force_after`` 次仍同帧：返回 ``"force"``，强制跑一整轮决策——
      否则"画面真的静止（例如静态弹窗）"会被误当成"卡住"而永不出手。

    计数在 ``force`` 之后归零，避免"前置失败后每轮都去抢前台"。
    """

    SKIP = "skip"
    REFOCUS = "refocus"
    FORCE = "force"
    PROCEED = "proceed"

    def __init__(self, refocus_after: int = 6, force_after: int = 14) -> None:
        if refocus_after < 1:
            raise ValueError("refocus_after 必须 >= 1")
        if force_after <= refocus_after:
            raise ValueError("force_after 必须大于 refocus_after")
        self.refocus_after = int(refocus_after)
        self.force_after = int(force_after)
        self._streak = 0

    @property
    def streak(self) -> int:
        return self._streak

    def reset(self) -> None:
        """清零连续同帧计数。

        主动点击之后要调用：点「已经选中的场次」这类操作**不会改变画面**，
        若不清零，门控会把它当成"卡住"，连着跳过十几轮，把后续的匹配拖死
        （2026-12-29 06:51 真机实证：点完场次后连续 6 次"画面无变化"）。
        """
        self._streak = 0

    def note(self, same_frame: bool) -> str:
        if not same_frame:
            self._streak = 0
            return self.PROCEED
        self._streak += 1
        if self._streak >= self.force_after:
            self._streak = 0
            return self.FORCE
        if self._streak == self.refocus_after:
            return self.REFOCUS
        return self.SKIP


def refocus_game_window(
    controller: Any,
    *,
    log_event: Any,
    gate: Optional["FrameDiffGate"] = None,
    streak: int = 0,
) -> str:
    """前置游戏窗口并重置帧对照。返回 ``"ok"`` / ``"no_controller"`` / ``"failed"``。

    放在这里而不是 app 里，是为了能用替身直接跑：真机事故（2026-12-29 06:38）
    就是这段代码调了一个不存在的方法（``self._emit``），AttributeError 冒到
    一条龙的 ``operation.execute`` 后整条指令直接「执行出错」。

    ``log_event`` 由调用方注入（通常是 ``app._log_json``），所以本模块不依赖
    一条龙框架，普通 pytest 就能覆盖。
    """
    log_event(
        "focus_retry",
        streak=streak,
        controller=type(controller).__name__ if controller is not None else None,
    )
    if controller is None:
        return "no_controller"
    try:
        controller.active_window()
    except Exception as exc:  # 抢焦点失败不该中断挂机
        log_event("focus_error", error=f"{type(exc).__name__}: {exc}")
        return "failed"
    if gate is not None:
        try:
            gate.reset()
        except Exception as exc:  # 重置只是优化，失败不影响判定
            log_event("focus_reset_error", error=f"{type(exc).__name__}: {exc}")
    return "ok"


@dataclass(frozen=True)
class BoardQuickStats:
    cells: int
    bright: int
    saturated: int
    looks_like_board: bool


def is_screen_black(frame: Any, threshold: float = BLACK_MEAN) -> bool:
    arr = _as_array(frame)
    if arr is None:
        return True
    return float(arr[..., :3].mean()) < threshold


def quick_board_stats(
    frame: Any,
    rect_1080: Sequence[int],
    *,
    rows: int,
    cols: int,
    base: tuple[int, int] = (1920, 1080),
) -> Optional[BoardQuickStats]:
    """向量化粗判：把盘面 ROI 切成 ``rows x cols``，统计"亮"和"高饱和"格数。

    返回 ``None`` 表示这帧不可用（尺寸不够/ROI 越界），上层应回退到精确路径。
    """
    arr = _as_array(frame)
    if arr is None:
        return None
    h, w = arr.shape[:2]
    sx, sy = w / base[0], h / base[1]
    x1, y1, x2, y2 = (int(rect_1080[0] * sx), int(rect_1080[1] * sy),
                      int(rect_1080[2] * sx), int(rect_1080[3] * sy))
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(w, x2), min(h, y2)
    if x2 - x1 < cols or y2 - y1 < rows:
        return None

    roi = arr[y1:y2, x1:x2, :3].astype(np.float32)
    ch, cw = roi.shape[0] // rows, roi.shape[1] // cols
    # 单格小于 6px 时统计已经没有意义（一份"1px 的格子"既可能全亮也可能全暗），
    # 这种帧必须交回精确路径或直接放弃，而不是给出一个看似有效的结论。
    if ch < 6 or cw < 6:
        return None
    bright = 0
    saturated = 0
    for r in range(rows):
        for c in range(cols):
            cell = roi[r * ch:(r + 1) * ch, c * cw:(c + 1) * cw]
            mx = cell.max(axis=2)
            mn = cell.min(axis=2)
            mean_bright = float(mx.mean())
            sat = float((mx - mn).mean())
            if mean_bright > 70:
                bright += 1
            if sat > 45:
                saturated += 1
    cells = rows * cols
    # 判据：至少要有一小半格子是亮的，且出现一定数量的强色块（金/紫/绿）
    looks = bright >= max(1, cells // 3) and saturated >= max(1, cells // 4)
    return BoardQuickStats(cells=cells, bright=bright, saturated=saturated, looks_like_board=looks)


__all__ = ["FrameDiffGate", "BoardQuickStats", "is_screen_black", "quick_board_stats", "THUMB"]
