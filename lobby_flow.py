"""大厅流程：选角色 → 选场次 → 点匹配，每轮只输出**一步**。

三条设计约束（都来自真机/用户反馈）：

1. **先选角色，后匹配**。用户 2026-12-29 明确：角色只能在进房前选定，匹配开始后
   无法更换。所以本模块只在大厅阶段产出"点头像 / 选角色 / 确认"动作，
   一旦进入对局（``MATCH_*`` 阶段）调用方就根本不该调它。
2. **每轮一步、每轮重算**。状态全部从**当帧 OCR** 重新推导（幂等），
   不做"上一步做完就假定成功了"的隐式状态机——OCR 抖动、弹窗打断都能自愈。
3. **不猜坐标**。文字类动作靠 OCR 命中文字；头像这种没有文字的元素才用固定 ROI
   （``area``），并在日志里标明"靠 ROI 兜底"。都认不出就 ``STOP``，把当帧文本留给
   ``lobby_stuck`` 事件，而不是盲点。

纯函数，无点击、无截图，可单测。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional, Sequence

from . import agent as agent_mod
from . import const
from .lobby import LobbyState


class StepKind(str, Enum):
    CLICK_TEXT = "click_text"     # 点 OCR 命中的文字
    CLICK_AREA = "click_area"     # 点固定 ROI（只用于头像这类无文字元素）
    CONFIRM = "confirm"           # 点「确认选择」，完成切人
    MATCH = "match"               # 点匹配（会花门票，受 dry_run 约束）
    READY = "ready"               # 点「准备」（匹配成功后的全员确认弹窗，不花钱）
    WAIT = "wait"                 # 什么都不做，等下一帧
    STOP = "stop"                 # 认不出画面：停手并留证据


#: 选人界面的确认按钮
CONFIRM_TEXTS: tuple[str, ...] = ("确认选择", "确定", "确认", "装备", "锁定")
#: 匹配入口（越靠前越精确）
MATCH_TEXTS: tuple[str, ...] = ("开始匹配", "匹配队友", "快速匹配", "匹配", "准备")
#: 已经在房内/匹配中的提示词
IN_MATCH_HINTS: tuple[str, ...] = ("等待其他玩家", "匹配中", "即将开始", "准备阶段", "已准备")

#: 匹配成功后的「全员准备」弹窗（2026-12-29 13:09 真机实拍）：
#: 标题「匹配成功 / 全员准备后将进入 / 富豪场」，四个头像，底部「拒绝」「准备」两个按钮。
#: 不点「准备」就永远进不了对局——这是脚本卡在大厅真正原因之一。
READY_HINTS: tuple[str, ...] = ("匹配成功", "全员准备", "准备后将进入")
#: 弹窗底部的两个按钮：拒绝 / 准备
READY_TEXTS: tuple[str, ...] = ("准备", "立即准备")


@dataclass(frozen=True)
class LobbyStep:
    kind: StepKind
    label: str
    texts: tuple[str, ...] = ()
    #: 1080p 基准的 ROI ``(x1, y1, x2, y2)``，只给没有文字可 OCR 的元素用
    area: Optional[tuple[int, int, int, int]] = None
    reason: str = ""
    #: 会不会花钱（只有 MATCH 为 True，其余为 False）
    costs_money: bool = False

    def as_payload(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "label": self.label,
            "texts": list(self.texts),
            "area": list(self.area) if self.area else None,
            "reason": self.reason,
            "costs_money": self.costs_money,
        }


def _has(texts: Sequence[str], words: Sequence[str]) -> str:
    """返回第一个命中的词（没命中返回空串）。"""
    for word in words:
        if any(word in t for t in texts):
            return word
    return ""


def _on_char_select(texts: Sequence[str]) -> bool:
    """是不是停在选人界面：出现确认类按钮，且同屏没有匹配类按钮。"""
    return bool(_has(texts, CONFIRM_TEXTS)) and not _has(texts, MATCH_TEXTS)


def plan(
    *,
    state: Optional[LobbyState],
    texts: Sequence[str],
    target_agent: Optional[str],
    arena: Optional[str] = None,
    balance_known: bool = True,
    arena_confirmed: bool = False,
) -> LobbyStep:
    """给出**当前这一帧**该做的唯一一步。"""
    texts = [str(t) for t in (texts or [])]
    target = agent_mod.spec(target_agent)
    equipped = agent_mod.detect_equipped(texts)

    # ⓪ 匹配成功弹窗：最优先。它是覆盖层，下面的选人/场次判断全部作废。
    if _has(texts, READY_HINTS) and _has(texts, READY_TEXTS):
        return LobbyStep(
            kind=StepKind.READY,
            label="匹配成功：点「准备」",
            texts=READY_TEXTS,
            reason="出现全员准备弹窗，不点进不了对局",
        )

    # ① 选人界面：先把目标角色点掉，再点确认
    if _on_char_select(texts):
        if target.click_names and _has(texts, target.click_names):
            return LobbyStep(
                kind=StepKind.CLICK_TEXT,
                label=f"选人：点「{target.name}」",
                texts=target.click_names,
                reason=f"选人界面命中目标角色名，当前已装备={agent_mod.display_name(equipped)}",
            )
        return LobbyStep(
            kind=StepKind.CONFIRM,
            label="选人：确认选择",
            texts=CONFIRM_TEXTS,
            reason="选人界面且已能看到确认按钮，先落下确认",
        )

    # ② 还在匹配/房内：不碰角色，只等
    if _has(texts, IN_MATCH_HINTS):
        return LobbyStep(kind=StepKind.WAIT, label="等待匹配/开局", reason="画面出现匹配中提示")

    switch = agent_mod.needs_switch(equipped, target_agent)
    in_lobby = state is not None and (state.arena != "unknown" or state.can_enter or bool(state.rooms))

    # ③ 角色不对（或认不出）且确认站在大厅：先点头像去选人
    if in_lobby and target.key != "general" and switch is not False:
        why = "当前角色认不出（徽章没读到）" if switch is None else \
            f"当前={agent_mod.display_name(equipped)}，目标={target.name}"
        return LobbyStep(
            kind=StepKind.CLICK_AREA,
            label=f"大厅：点头像换角色（目标 {target.name}）",
            area=const.ROI_LOBBY_AVATAR,
            reason=why,
        )

    # ④ 场次不对（含"没认出来"）：点配置里的那个场次标签。
    # 真机（2026-12-29 06:41）：三张场次卡（大众/新贵/富豪）同时可见，
    # ``detect_arena`` 只会读到 ``public``，所以判据不能写成 ``arena == "unknown"``
    # ——那样永远不点，富豪场永远选不上。
    if (in_lobby and state is not None and not arena_confirmed
            and state.arena != const.canonical_arena(arena)):
        arena_name = const.ARENA_DISPLAY_NAMES[const.canonical_arena(arena)]
        return LobbyStep(
            kind=StepKind.CLICK_TEXT,
            label=f"大厅：选场次「{arena_name}」",
            texts=(arena_name, arena_name.replace("场", "")),
            reason=f"当前认成 {state.arena}，按配置点「{arena_name}」",
        )

    # ⑤ 认出场次（且角色就绪）：点匹配
    hit = _has(texts, MATCH_TEXTS)
    if hit:
        if not balance_known:
            # 门票要花钱，余额读不到就不点：宁可多等一帧，也不要在未知余额下进场。
            return LobbyStep(
                kind=StepKind.WAIT,
                label="大厅：余额不可读，暂不点匹配",
                reason="匹配要花门票；余额 OCR 失败时先等它恢复",
            )
        return LobbyStep(
            kind=StepKind.MATCH,
            label=f"大厅：点「{hit}」开始匹配",
            texts=MATCH_TEXTS,
            reason="场次与角色都就绪",
            costs_money=True,
        )

    # ⑤' 没有"匹配"二字也要能点：真机那个按钮的字全屏 OCR 读不到（描边吃字形）。
    # 场次已就位 + 余额可读，就按 ROI 点右下角；点完画面会变「匹配中」，下一轮走 ②。
    if in_lobby and balance_known:
        return LobbyStep(
            kind=StepKind.MATCH,
            label="大厅：点右下角匹配按钮（ROI 兜底）",
            texts=(),
            area=const.ROI_LOBBY_MATCH_BTN,
            reason="匹配按钮无文字可 OCR，按 ROI 点",
            costs_money=True,
        )

    if in_lobby:
        return LobbyStep(
            kind=StepKind.WAIT,
            label="大厅：等待匹配按钮出现",
            reason="在场次界面但没看到匹配按钮（可能在加载）",
        )
    return LobbyStep(kind=StepKind.STOP, label="大厅：认不出画面", reason="没有场次特征也没有匹配/确认按钮")


__all__ = [
    "StepKind", "LobbyStep", "plan", "CONFIRM_TEXTS", "MATCH_TEXTS", "IN_MATCH_HINTS",
]
