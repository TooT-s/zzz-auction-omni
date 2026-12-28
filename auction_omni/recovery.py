"""恢复导航：判断"现在是不是卡住了"，以及卡住时该做哪一个动作。

挂机能不能连轴转，取决于**异常之后能不能自己走回大厅**。所以这里不写死
"点某个坐标"，而是产出一个**语义动作**，由 :mod:`auction_omni.app` 去映射成点击：

==================  ==========================================================
动作               触发
==================  ==========================================================
``DISMISS_MODAL``   出现确认类弹窗（「确定」「知道了」「关闭」）
``RETURN_LOBBY``    被请离房间 / 房间解散 / 房间已结束 → 回大厅重排
``CLOSE_OVERLAY``   局内浮层（规则说明、奖励预览）挡住画面
``WAIT``            只是慢（匹配中、过场动画），等下一帧
``STOP``            需要人（预测器未激活、余额不足、连续未知）
==================  ==========================================================

幂等：每个动作都带 ``key``，同一帧重复算出来的动作 key 相同，上层因此可以
"看到同一个 key 就跳过"，不会对同一个弹窗连点五次。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import Enum
from typing import Iterable, Optional, Sequence

MODAL_WORDS = ("确定", "知道了", "确认", "关闭", "取消")
KICKED_WORDS = ("请离", "房间解散", "已解散", "房间已结束", "匹配失败", "重新匹配", "返回大厅")
ROOM_ERROR_WORDS = ("房间不存在", "人数已满", "房间已满", "无法进入", "已结束")
OVERLAY_WORDS = ("规则说明", "奖励预览", "点击任意位置", "继续")
BLOCKER_WORDS = ("未激活", "消息码", "签名码", "版本不兼容")
BANKRUPT_WORDS = ("余额不足", "硬币不足", "无法支付")


class Recovery(str, Enum):
    NONE = "none"
    WAIT = "wait"
    DISMISS_MODAL = "dismiss_modal"
    RETURN_LOBBY = "return_lobby"
    CLOSE_OVERLAY = "close_overlay"
    STOP = "stop"


# 兼容 app.py 里已有的名字（watchdog.Recovery 有自己的 WAIT/STOP/BACK_TO_LOBBY）
BACK_TO_LOBBY = Recovery.RETURN_LOBBY


@dataclass(frozen=True)
class RecoveryPlan:
    action: Recovery
    reason: str
    key: str
    evidence: tuple[str, ...] = ()

    @property
    def is_action(self) -> bool:
        return self.action in (Recovery.DISMISS_MODAL, Recovery.RETURN_LOBBY, Recovery.CLOSE_OVERLAY)

    def as_payload(self) -> dict[str, str]:
        return {"action": self.action.value, "reason": self.reason, "key": self.key}


def _key(action: Recovery, phase: str, hits: Sequence[str]) -> str:
    raw = f"{action.value}|{phase}|{'|'.join(sorted(set(hits)))}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _hits(texts: Iterable[str], words: Sequence[str]) -> tuple[str, ...]:
    out: list[str] = []
    for text in texts:
        s = str(text or "")
        for w in words:
            if w and w in s:
                out.append(w)
    return tuple(out)


def plan_recovery(
    phase: str,
    texts: Iterable[str],
    *,
    unknown_streak: int = 0,
    stuck_seconds: float = 0.0,
    stuck_limit: float = 180.0,
    unknown_limit: int = 8,
) -> RecoveryPlan:
    """给出一个恢复动作。**优先级：需要人的 > 弹窗 > 回大厅 > 等**。"""
    seq = [str(t or "") for t in (texts or ())]

    blockers = _hits(seq, BLOCKER_WORDS)
    if blockers:
        return RecoveryPlan(Recovery.STOP, f"需要人工处理：{blockers[0]}",
                            _key(Recovery.STOP, phase, blockers), blockers)

    bankrupt = _hits(seq, BANKRUPT_WORDS)
    if bankrupt:
        return RecoveryPlan(Recovery.STOP, f"资金不足：{bankrupt[0]}",
                            _key(Recovery.STOP, phase, bankrupt), bankrupt)

    modals = _hits(seq, MODAL_WORDS)
    if modals:
        # 弹窗只在"不该有它的阶段"才算异常；终拍确认弹窗由执行层单独处理
        return RecoveryPlan(Recovery.DISMISS_MODAL, f"确认弹窗：{modals[0]}",
                            _key(Recovery.DISMISS_MODAL, phase, modals), modals)

    kicked = _hits(seq, KICKED_WORDS)
    if kicked:
        return RecoveryPlan(Recovery.RETURN_LOBBY, f"被请离/房间失效：{kicked[0]}",
                            _key(Recovery.RETURN_LOBBY, phase, kicked), kicked)

    room_err = _hits(seq, ROOM_ERROR_WORDS)
    if room_err:
        return RecoveryPlan(Recovery.RETURN_LOBBY, f"房间错误：{room_err[0]}",
                            _key(Recovery.RETURN_LOBBY, phase, room_err), room_err)

    overlay = _hits(seq, OVERLAY_WORDS)
    if overlay and phase not in ("CLUE_BUY", "CLUE_AUCTION", "FINAL_BID"):
        return RecoveryPlan(Recovery.CLOSE_OVERLAY, f"浮层遮挡：{overlay[0]}",
                            _key(Recovery.CLOSE_OVERLAY, phase, overlay), overlay)

    if unknown_streak >= unknown_limit:
        return RecoveryPlan(Recovery.STOP, f"连续 {unknown_streak} 次无法识别画面，停手等人工",
                            _key(Recovery.STOP, phase, ()), ())

    if stuck_seconds >= stuck_limit:
        # 同一阶段停太久：先回大厅而不是直接停手——大多数情况是"卡在过场/被踢"
        return RecoveryPlan(Recovery.RETURN_LOBBY, f"同一阶段停留 {int(stuck_seconds)}s 超过上限",
                            _key(Recovery.RETURN_LOBBY, phase, ("stuck",)), ("stuck",))

    return RecoveryPlan(Recovery.NONE, "", "")


__all__ = [
    "Recovery", "RecoveryPlan", "plan_recovery", "BACK_TO_LOBBY",
    "MODAL_WORDS", "KICKED_WORDS", "ROOM_ERROR_WORDS", "OVERLAY_WORDS",
    "BLOCKER_WORDS", "BANKRUPT_WORDS",
]
