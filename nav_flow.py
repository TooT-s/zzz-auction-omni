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
    # 标题页三个候选（1080p）。真机 2026-12-29 发现：OCR 给的 (960,886) 点不到按钮，
    # 而物理截图里按钮在 (1385,887)（窗口 2280x1334 @ (280,6)）→ 折算 1080p 约 (930,713)。
    # OCR 框与真实按钮差了约 170px，所以这里不走 OCR，按候选轮着试，谁能进游戏留谁。
    "标题页-进入游戏": (860, 655, 1010, 775),
    "标题页-中央": (880, 450, 1040, 630),
    "标题页-下沿": (880, 830, 1040, 950),
}

#: 标题页候选点击区（按 title_clicks 轮换）
TITLE_CLICK_AREAS: tuple[str, ...] = ("标题页-进入游戏", "标题页-中央", "标题页-下沿")

#: 三个坐标都点不动时改按的键（按 title_clicks 轮换）
TITLE_KEYS: tuple[str, ...] = ("space", "enter")

#: 标题页/登录后 CG 页上的「点一下继续」字样（2026-12-29 真机实测：
#: 游戏重启后停在标题页，decide 不认这屏，直接走到兜底乱按，永远进不去）。
TITLE_HINTS: tuple[str, ...] = (
    "点击进入游戏", "点击进入", "点击任意处", "点击任意位置", "点击屏幕", "点击开始",
)

#: 出现这些词说明**已经在游戏里**，此时不该再把「点击进入游戏」当标题页
#: （活动页/手册/大厅都可能混进无关的大字）。
IN_GAME_HINTS: tuple[str, ...] = (
    "拍卖大亨", "迷宫诡域", "周期征讨", "丽都城募", "快捷手册", "作战", "前往",
)

#: 原生导航的目标画面名（一条龙的 screens 配置里就是这么命名的）
GOTO_QUICK_MANUAL = "快捷手册-作战"

#: 后台虚拟手柄模式下键盘键要映射成手柄动作名（upstream input_helper.py 的实测值）
GAMEPAD_KEYS: dict[str, str] = {"f2": "compendium"}

MAX_ESC_STEPS = 4

#: 迷宫诡域主界面（右侧有「拍卖大亨」卡片）独有的锚点词。
#: 活动页虽然也写着「拍卖大亨」，但没有这些词，所以不会互相误判。
MAZE_HUB_HINTS: tuple[str, ...] = (
    "辉金中枢", "智造工坊", "研发中心", "仓储枢纽", "前往空洞", "解算中心", "赛季等级",
)

#: 大世界主界面（底部一排功能入口）的锚点词。2026-12-29 真机实测：主界面的活动面板里
#: 就写着「丽都城募」，于是规则 ② 每 2 秒按一次 ESC，永远退不出去也进不了大厅。
#: 命中 ≥3 个即认定在主界面，改按 F2 开快捷手册（afk 的 F2 原生链路）。
MAIN_WORLD_HINTS: tuple[str, ...] = (
    "代理人", "快捷手册", "仓库", "邮件", "设置", "活动", "绳网", "调查员",
)
#: 快捷手册左侧页签，用来确认"确实在手册里"（≥2 个命中才算）
MANUAL_TABS: tuple[str, ...] = ("目标", "日常", "训练", "作战", "战术")
MANUAL_HINTS: tuple[str, ...] = (
    "迷宫诡域", "暗狱求生", "本周悬赏积分", "悬赏积分获取上限", "周期征讨",
)
ACTIVITY_HINTS: tuple[str, ...] = ("贝果计划", "拍卖大亨", "活动总览", "限时活动")
WORLD_SCREENS: tuple[str, ...] = ("大世界-普通", "大世界-勘域")
#: 活动页上的泛化入口（afk 用同一组，且**不要求**挨着"拍卖大亨"：
#: 活动页上能点进拍卖大亨的就是这两种形态，锚点要求会把路堵死）
GENERIC_ENTRIES: tuple[str, ...] = ("前往参与", "开始游戏", "进入活动", "立即参与", "前往")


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
    #: 泛化入口（前往/开始游戏/…）必须挨着这个文字才算数。
    #: 活动页上每个活动都有一个「前往」，盲点第一个就会点进别的活动，
    #: 既浪费体力又不是我们要去的地方。
    #: （注：早先注释写着"真机实测点「前往」进了丽都城募"，但 2026-12-29 的
    #: 真机日志里用户指出那一下是他自己点的、插件其实一下都没生效，故此说法撤回，
    #: 真正发生了什么见 docs/11 第 7 节"还没确认的"。锚点要求本身与这条撤回无关：
    #: 它防的是"盲点第一个前往"，而这一点由界面结构本身成立。）
    require_anchor: str = ""
    anchor_max_dy: int = 260


@dataclass(frozen=True)
class NavState:
    """跨轮记忆：同一帧不要重复按同一个键，也不要无限 ESC。"""

    esc_steps: int = 0
    misclick: int = 0
    goto_tried: bool = False
    back_clicks: int = 0
    back_to_world_tried: bool = False
    f2_tried: bool = False
    #: 标题页「点击进入游戏」点了几次（每次点完要等读条，别把它算成僵持）
    title_clicks: int = 0
    #: 同一个入口连点了几次（靠"动作重复"判断僵持，不依赖画面变化回调）
    last_click_key: str = ""
    click_streak: int = 0

    def reset_streak(self) -> "NavState":
        return replace(self, esc_steps=0, goto_tried=False, back_clicks=0,
                       back_to_world_tried=False, f2_tried=False,
                       last_click_key="", click_streak=0)


#: 同一个入口连点这么多次还不换画面，就判定僵持，改走"退回大世界重来"
CLICK_STREAK_LIMIT = 3


def _joined(texts: Iterable[str]) -> str:
    return " ".join(str(t) for t in texts or ())


def _first_hit(texts: Iterable[str], candidates: Iterable[str]) -> Optional[str]:
    """返回第一个命中的候选词（按 candidates 顺序，保证同一画面结论稳定）。"""
    joined = _joined(texts)
    for word in candidates:
        if word and word in joined:
            return word
    return None


def _click_or_retreat(
    action: NavAction, key: str, state: NavState, why: str
) -> tuple[NavAction, NavState]:
    """同一入口连点 ``CLICK_STREAK_LIMIT`` 次还没换画面，就退回大世界重走。

    为什么按"动作重复"而不是"画面无变化"判断：一条龙那边画面没变时有时不回调
    本节点，真机上表现就是日志刷「点『前往』（已点）」而计数永远不涨。
    动作重复是本地就能观测到的事实，不依赖外部回调。
    """
    streak = state.click_streak + 1 if state.last_click_key == key else 1
    if streak >= CLICK_STREAK_LIMIT:
        return (
            NavAction(
                NavKind.BACK_TO_WORLD,
                f"同一入口连点 {streak} 次无效（{why}）：退回大世界重走",
                wait=1.2,
            ),
            replace(state, last_click_key="", click_streak=0,
                    back_to_world_tried=True, esc_steps=0, goto_tried=False),
        )
    return (
        action,
        replace(state, last_click_key=key, click_streak=streak,
                esc_steps=0, goto_tried=False, f2_tried=False),
    )


def decide(
    phase: str, texts: Iterable[str], state: NavState, screen: str = ""
) -> tuple[NavAction, NavState]:
    """看一帧，给出「下一步做什么」和更新后的计数。纯函数，可单测。

    判定顺序照抄 ``auction_afk/nav_flow.py::execute_enter_auction_lobby``
    （那是能在真机上跑通的那一份）：

        迷宫诡域主界面 → 丽都城募 → 快捷手册（前往/周期征讨/作战）
        → 活动页（先点「拍卖大亨」，再点泛化入口）→ 大世界（原生导航/F2）
        → 兜底（返回 → 关闭 → ESC×4 → BackToNormalWorld）

    顺序本身就是判据：先认"这一屏独有"的词，再认"到处都有"的词。
    """
    texts = list(texts or ())
    joined = _joined(texts)

    if phase == "LOBBY":
        return NavAction(NavKind.DONE, "已到达拍卖大亨大厅", wait=0.6), state.reset_streak()

    if phase in IN_MATCH_PHASES:
        # 比赛内：绝不导航（导航的键与点击都可能被游戏当成出价/确认）
        return NavAction(NavKind.HAND_OVER, "比赛内画面，交回决策层", wait=0.0), state.reset_streak()

    # ⓪ 标题页：游戏重启后停在「点击进入游戏」，decide 不认这屏就会走到兜底
    # （返回/关闭/ESC/F2 对标题页全无效），于是每 3 秒刷一条「导航已试遍」永远进不去。
    # 这里必须点按钮本身：真机实测空按 ESC/F2 都会让标题页的 CG 换个镜头，看着像"有反应"。
    title = _first_hit(texts, TITLE_HINTS)
    if title and not any(k in joined for k in IN_GAME_HINTS):
        n = state.title_clicks
        if n < len(TITLE_CLICK_AREAS):
            area = TITLE_CLICK_AREAS[n]
            return (
                NavAction(NavKind.CLICK_TEXT, f"标题页：点「{title}」进入游戏（{area}）",
                          texts=(), area=area, wait=5.0),
                replace(state, title_clicks=n + 1),
            )
        # 三个坐标都点不动 → 改按键盘（标题页播放器常常只吃键，不吃合成点击）
        key = TITLE_KEYS[(n - len(TITLE_CLICK_AREAS)) % len(TITLE_KEYS)]
        return (
            NavAction(NavKind.TAP_KEY, f"标题页：按 {key} 进入游戏", key=key, wait=5.0),
            replace(state, title_clicks=n + 1),
        )

    # ⓪.5 大世界主界面：底部一排功能入口（代理人/快捷手册/活动/设置…）。
    # 必须先开快捷手册，否则会掉进规则 ②（活动面板里写着「丽都城募」）无限 ESC。
    if sum(1 for k in MAIN_WORLD_HINTS if k in joined) >= 3 and "拍卖大亨" not in joined:
        # 主界面先走一条龙的原生导航（19:03 真机证明它能把人带到「快捷手册-作战」），
        # 只有原生导航试过仍无效时才退回 F2——直接按 F2 在真机上按了 8 次都没反应。
        if not state.goto_tried:
            return (
                NavAction(NavKind.GOTO_SCREEN, "主界面：原生导航到快捷手册-作战",
                          screen=GOTO_QUICK_MANUAL, wait=1.2),
                replace(state, goto_tried=True),
            )
        return (
            NavAction(NavKind.TAP_KEY, "主界面：按 F2 开快捷手册", key="f2", wait=1.8),
            state.reset_streak(),
        )

    # ① 迷宫诡域主界面：右侧卡片点「拍卖大亨」直接进大厅
    if "拍卖大亨" in joined and any(k in joined for k in MAZE_HUB_HINTS):
        return (
            NavAction(NavKind.CLICK_TEXT, "迷宫诡域主界面：点「拍卖大亨」入口",
                      texts=("拍卖大亨",), area="迷宫诡域-拍卖大亨入口", wait=1.5),
            state.reset_streak(),
        )

    # ② 误入「丽都城募」（战令界面）：立刻 ESC。
    # 三条排除都很必要：同屏有手册词汇 → 其实在手册；同屏有「拍卖大亨」→ 其实在活动页
    # （活动页横幅就写着丽都城募）。只凭"文本里含丽都城募"就 ESC，会在活动页无限后退。
    if (
        "丽都城募" in joined
        or ("城募等级" in joined and any(k in joined for k in ("成长计划", "典藏计划", "城募奖励")))
    ) and not any(k in joined for k in ("迷宫诡域", "暗狱求生", "周期征讨", "拍卖大亨")) and (
        sum(1 for k in MAIN_WORLD_HINTS if k in joined) < 3
    ):
        return (
            NavAction(NavKind.TAP_KEY, "退出丽都城募", key="esc", wait=1.0),
            replace(state, misclick=state.misclick + 1, esc_steps=state.esc_steps + 1),
        )

    # ③ 快捷手册（F2）：迷宫诡域「前往」→ 周期征讨页签 → 作战页签
    manual_tabs_hit = sum(1 for k in MANUAL_TABS if k in joined)
    if any(k in joined for k in MANUAL_HINTS) or ("作战" in joined and manual_tabs_hit >= 2):
        # 手册里「迷宫诡域：暗狱求生」右侧那个「前往」经常 OCR 不到（浅色小字），
        # 所以只要有活动名就直接点，点不到再退到 1080p 兜底矩形（afk 就是这么做的）。
        if "迷宫诡域" in joined or "暗狱求生" in joined:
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
        return (
            NavAction(NavKind.CLICK_TEXT, "快捷手册：点顶部「作战」",
                      texts=("作战",), area="手册-作战页签", wait=1.2),
            state.reset_streak(),
        )

    # ④ 活动页：先点卡片标题，再点泛化入口（不要求锚点——这一屏只有这两种形态）
    if any(k in joined for k in ACTIVITY_HINTS):
        if "拍卖大亨" in joined or "迷宫诡域" in joined:
            return _click_or_retreat(
                NavAction(NavKind.CLICK_TEXT, "活动页：点「拍卖大亨 / 迷宫诡域」",
                          texts=("拍卖大亨", "迷宫诡域"), wait=1.5),
                "click:活动页卡片", state, "活动页没进大厅",
            )
        entry = _first_hit(texts, GENERIC_ENTRIES)
        if entry:
            return _click_or_retreat(
                NavAction(NavKind.CLICK_TEXT, f"活动页：点「{entry}」",
                          texts=(entry,), wait=1.5),
                f"click:{entry}", state, "活动页没进大厅",
            )
        return NavAction(NavKind.WAIT, "活动页加载中", wait=1.2), state

    # ⑤ 大世界：优先原生导航，再按 F2
    if screen in WORLD_SCREENS:
        if not state.goto_tried:
            return (
                NavAction(NavKind.GOTO_SCREEN, "原生导航到快捷手册-作战",
                          screen=GOTO_QUICK_MANUAL, wait=1.2),
                replace(state, goto_tried=True),
            )
        return (
            NavAction(NavKind.TAP_KEY, "按 F2 打开快捷手册", key="f2", wait=1.5),
            replace(state, f2_tried=True),
        )

    # ⑥ 兜底：先点「返回」「关闭」，再逐步 ESC，最后交给一条龙的 BackToNormalWorld。
    # 每一步只做一次，避免在同一帧上反复按（步骤计数由 state 记着）。
    if state.back_clicks < 2:
        word = "返回" if state.back_clicks == 0 else "关闭"
        return (
            NavAction(NavKind.CLICK_TEXT, f"兜底：点「{word}」退回大世界",
                      texts=(word,), wait=1.1),
            replace(state, back_clicks=state.back_clicks + 1),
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


def plan_text_point_near(
    rows: Iterable[object],
    texts: Iterable[str],
    anchor: str,
    max_dy: int = 260,
) -> Optional[tuple[int, int]]:
    """找「挨着 anchor 的那个候选词」的框中心；没有 anchor 或都不挨着就返回 None。

    活动页上「前往」有一排，第一个不是我们的。这里按"同行或上下 max_dy 像素内、
    竖向距离最小者优先、其次横向最近"来挑，避免盲点第一个把人带进别的活动。
    """
    candidates = [t for t in (texts or ()) if t]
    anchor = str(anchor or "")
    if not candidates or not anchor:
        return None

    def _box(row: object) -> tuple[int, int, int, int]:
        x = int(getattr(row, "x", 0) or 0)
        y = int(getattr(row, "y", 0) or 0)
        w = int(getattr(row, "w", 0) or 0)
        h = int(getattr(row, "h", 0) or 0)
        return x + w // 2, y + h // 2, w, h

    anchor_points: list[tuple[int, int]] = []
    for row in rows or ():
        if anchor in str(getattr(row, "text", "") or ""):
            cx, cy, _w, _h = _box(row)
            anchor_points.append((cx, cy))
    if not anchor_points:
        return None

    best: Optional[tuple[tuple[int, int], tuple[int, int]]] = None
    for row in rows or ():
        text = str(getattr(row, "text", "") or "")
        if not any(word in text for word in candidates):
            continue
        cx, cy, _w, _h = _box(row)
        for ax, ay in anchor_points:
            dy = abs(cy - ay)
            if dy > max_dy:
                continue
            score = (dy, abs(cx - ax))
            if best is None or score < best[0]:
                best = (score, (cx, cy))
    return None if best is None else best[1]
