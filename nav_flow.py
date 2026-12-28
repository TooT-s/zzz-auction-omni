"""从任意界面走到「拍卖大亨」大厅的导航状态机（纯逻辑，无 IO）。

## 为什么需要它

应用一启动只认拍卖大亨**自己**的画面（大厅 / 房间 / 出价 / 结算）。玩家停在
大世界、快捷手册、活动页或别的副本里时，``classify_phase`` 只能给 ``UNKNOWN``，
watchdog 等满 20 轮就报「长时间无法识别画面」——真机上表现就是**卡住不动**。

## 链路从哪来

与 ``plugins/auction_afk/auction_afk/nav_flow.py`` 的 ``execute_enter_auction_lobby``
同源（那是千王之王的实盘链路，1.1.3 仍在使用）：

    F2 开快捷手册 → 作战 → 周期征讨 → 迷宫诡域「前往」→ 拍卖大亨
    另有：活动页直接点「拍卖大亨 / 前往参与」、迷宫诡域主界面点「拍卖大亨」、
    误入「丽都城募」按 ESC 退出、其余界面「返回 → 关闭 → ESC×4 → 回大世界兜底」。

差别只在于：本模块**不直接点**，而是返回一个 :class:`NavAction`，由 ``app.py`` 执行。
好处是这条链路可以在没有游戏、没有 Qt 的情况下用假 OCR 文本跑单测
（见 ``tests/test_nav_flow.py``）。

## 口径

* ``phase`` 用本插件自己的词表（``engine/onedragon_vision.classify_phase``）；
* 文本匹配用 OCR 出来的短串，一律 ``in`` 判断，不做模糊匹配；
* 所有 1080p 矩形都标了来源，**未标定的坐标一律不给**（点错比不点更糟）。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from enum import Enum
from typing import Iterable, Optional


def event_line(event: str, **fields: object) -> dict[str, object]:
    """构造 ``events.jsonl`` 的一行，保留键冲突时给字段加 ``f_`` 前缀。

    为什么单独抽出来：真机首启崩过一次
    ``TypeError: AuctionOmniApp._log_json() got multiple values for argument 'kind'``
    ——``_log_json(kind: str, **fields)`` 被 ``_log_json("nav", kind=...)`` 调用，
    同一个参数名被喂了两次，异常直接把整条指令打成「执行失败 返回状态 异常」。

    日志写失败不该杀死挂机流程，所以这里做两件事：
    保留键（``ts`` / ``kind``）永远归本函数，业务字段撞名就加 ``f_`` 前缀，
    而不是让调用方去背"这个名字不能用作字段"的隐性规则。
    """
    line: dict[str, object] = {
        "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
        "kind": str(event),
    }
    for key, value in fields.items():
        line[f"f_{key}" if key in line else key] = value
    return line

#: 拍卖大亨自己的界面。命中这些就交给决策层，导航不插手。
AUCTION_PHASES = frozenset(
    {
        "LOBBY",
        "MATCH_READY",
        "VENUE_LOCKED",
        "CHARACTER_SELECT",
        "CLUE_BUY",
        "PUBLIC_CLUE",
        "CLUE_AUCTION",
        "FINAL_BID",
        "SETTLEMENT",
    }
)

#: 比赛内的阶段：这类画面不许导航（点一下就可能改动出价或结算）。
IN_MATCH_PHASES = frozenset(
    {
        "MATCH_READY",
        "VENUE_LOCKED",
        "CHARACTER_SELECT",
        "CLUE_BUY",
        "PUBLIC_CLUE",
        "CLUE_AUCTION",
        "FINAL_BID",
        "SETTLEMENT",
    }
)

#: 1080p 基准的点选矩形（左上右下）。
#: 两条都来自千王之王 nav_flow.py:339 / :366，坐标是它实盘在用的值，本插件**未自行标定**。
NAV_AREAS: dict[str, tuple[int, int, int, int]] = {
    "迷宫诡域-拍卖大亨入口": (1260, 600, 1890, 830),
    "手册-迷宫诡域前往": (1250, 540, 1700, 730),
}

#: 原生导航的目标画面名（一条龙的 screens 配置里就是这么命名的）
GOTO_QUICK_MANUAL = "快捷手册-作战"

#: 后台虚拟手柄模式下键盘键要映射成手柄动作名（upstream input_helper.py 的实测值）
GAMEPAD_KEYS: dict[str, str] = {"f2": "compendium"}

MAX_ESC_STEPS = 4


class NavKind(str, Enum):
    DONE = "done"                 # 已经在大厅
    HAND_OVER = "hand_over"       # 比赛内画面，交回决策层
    CLICK_TEXT = "click_text"     # 点 OCR 命中的文字
    CLICK_AREA = "click_area"     # OCR 没命中，点 1080p 矩形
    TAP_KEY = "tap_key"
    GOTO_SCREEN = "goto_screen"   # 一条龙原生导航
    BACK_TO_WORLD = "back_to_world"
    WAIT = "wait"


@dataclass(frozen=True)
class NavAction:
    kind: NavKind
    label: str
    texts: tuple[str, ...] = ()
    area: str = ""
    key: str = ""
    screen: str = ""
    wait: float = 0.8
    wait_sec: float = 0.0


@dataclass(frozen=True)
class NavState:
    """跨轮记忆：同一帧不要重复按同一个键，也不要无限 ESC。"""

    esc_steps: int = 0
    misclick: int = 0
    goto_tried: bool = False
    back_clicks: int = 0
    back_to_world_tried: bool = False
    f2_tried: bool = False

    def reset_streak(self) -> "NavState":
        return replace(self, esc_steps=0, goto_tried=False, back_clicks=0,
                       back_to_world_tried=False, f2_tried=False)


def _joined(texts: Iterable[str]) -> str:
    return " ".join(str(t) for t in texts or ())


def _first_hit(texts: Iterable[str], candidates: Iterable[str]) -> Optional[str]:
    """返回第一个命中的候选词（按 candidates 顺序，保证同一画面结论稳定）。"""
    joined = _joined(texts)
    for word in candidates:
        if word and word in joined:
            return word
    return None


def decide(
    phase: str, texts: Iterable[str], state: NavState
) -> tuple[NavAction, NavState]:
    """看一帧，给出「下一步做什么」和更新后的计数。纯函数，可单测。"""
    texts = list(texts or ())
    joined = _joined(texts)

    if phase == "LOBBY":
        return NavAction(NavKind.DONE, "已到达拍卖大亨大厅", wait=0.6), state.reset_streak()

    if phase in IN_MATCH_PHASES:
        # 比赛内：绝不导航（导航的键与点击都可能被游戏当成出价/确认）
        return NavAction(NavKind.HAND_OVER, "比赛内画面，交回决策层", wait=0.0), state.reset_streak()

    # 误入「丽都城募」（F2 快捷手册旁边的坑）——立刻 ESC，且记一次误点
    if "丽都城募" in joined:
        return (
            NavAction(NavKind.TAP_KEY, "退出丽都城募", key="esc", wait=1.0),
            replace(state, misclick=state.misclick + 1, esc_steps=state.esc_steps + 1),
        )

    # 快捷手册里：先认「迷宫诡域 → 前往」，再认页签
    if "前往" in joined and ("迷宫诡域" in joined or "暗狱求生" in joined):
        return (
            NavAction(NavKind.CLICK_TEXT, "快捷手册：迷宫诡域「前往」",
                      texts=("前往",), area="手册-迷宫诡域前往", wait=1.8),
            state.reset_streak(),
        )
    if "周期征讨" in joined:
        return (
            NavAction(NavKind.CLICK_TEXT, "快捷手册：切到「周期征讨」",
                      texts=("周期征讨",), wait=1.2),
            state.reset_streak(),
        )
    if "作战" in joined:
        return (
            NavAction(NavKind.CLICK_TEXT, "快捷手册：点顶部「作战」",
                      texts=("作战",), wait=1.2),
            state.reset_streak(),
        )

    # 活动页 / 迷宫诡域主界面：直接点入口
    if "拍卖大亨" in joined:
        return (
            NavAction(NavKind.CLICK_TEXT, "点「拍卖大亨」入口",
                      texts=("拍卖大亨",), area="迷宫诡域-拍卖大亨入口", wait=1.5),
            state.reset_streak(),
        )
    entry = _first_hit(texts, ("前往参与", "开始游戏", "进入活动", "立即参与", "前往"))
    if entry:
        return (
            NavAction(NavKind.CLICK_TEXT, f"活动页：点「{entry}」", texts=(entry,), wait=1.5),
            state.reset_streak(),
        )

    # 都不是：按「能退就退」的顺序兜底。每一步只做一次，避免在同一帧上反复按。
    if not state.goto_tried:
        return (
            NavAction(NavKind.GOTO_SCREEN, "原生导航到快捷手册-作战",
                      screen=GOTO_QUICK_MANUAL, wait=1.2),
            replace(state, goto_tried=True),
        )
    if state.esc_steps < MAX_ESC_STEPS:
        return (
            NavAction(NavKind.TAP_KEY, f"按 ESC 退回大世界（{state.esc_steps + 1}/{MAX_ESC_STEPS}）",
                      key="esc", wait=1.2),
            replace(state, esc_steps=state.esc_steps + 1),
        )
    if not state.back_to_world_tried:
        return (
            NavAction(NavKind.BACK_TO_WORLD, "原生「返回大世界」兜底", wait=1.0),
            replace(state, back_to_world_tried=True),
        )
    if not state.f2_tried:
        return (
            NavAction(NavKind.TAP_KEY, "按 F2 打开快捷手册", key="f2", wait=1.5),
            replace(state, f2_tried=True),
        )
    # 全试过了还是不认识：只等，不再乱按（乱按可能正中出价或确认）
    return NavAction(NavKind.WAIT, "导航已试遍，等待画面变化", wait=1.2), state


def plan_text_point(
    rows: Iterable[object], texts: Iterable[str]
) -> Optional[tuple[int, int]]:
    """在 OCR 行里找第一个命中候选词的框中心；找不到返回 None。

    ``rows`` 只要每项有 ``text/x/y``（可选 ``w/h``）即可，不绑定具体 OCR 实现。
    """
    candidates = [t for t in (texts or ()) if t]
    for row in rows or ():
        text = str(getattr(row, "text", "") or "")
        if not any(word in text for word in candidates):
            continue
        x = int(getattr(row, "x", 0) or 0)
        y = int(getattr(row, "y", 0) or 0)
        w = int(getattr(row, "w", 0) or 0)
        h = int(getattr(row, "h", 0) or 0)
        return x + w // 2, y + h // 2
    return None
