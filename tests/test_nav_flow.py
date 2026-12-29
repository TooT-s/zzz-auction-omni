"""导航状态机：从任意界面走到拍卖大亨大厅。

这些用例全部用**假 OCR 文本**驱动，不需要游戏、不需要 Qt、不需要一条龙。
真机卡住的直接原因就是这条链路缺失（应用只认拍卖大亨自己的画面，
停在别的界面时判定恒为 UNKNOWN，watchdog 干等 20 轮后报异常）。
"""
from __future__ import annotations

from dataclasses import replace

from auction_omni import nav_flow as N


def _decide(phase: str, texts: list[str], state: N.NavState | None = None):
    return N.decide(phase, texts, state or N.NavState())


def test_lobby_is_done_and_resets_counters() -> None:
    dirty = N.NavState(esc_steps=3, goto_tried=True, f2_tried=True)
    action, state = N.decide("LOBBY", ["拍卖大亨", "进入房间"], dirty)
    assert action.kind is N.NavKind.DONE
    assert state == N.NavState()


def test_in_match_phases_are_never_navigated() -> None:
    for phase in ("FINAL_BID", "CLUE_AUCTION", "SETTLEMENT", "CHARACTER_SELECT"):
        action, _ = _decide(phase, ["出价", "确认"])
        assert action.kind is N.NavKind.HAND_OVER, phase


def test_title_screen_clicks_enter_game() -> None:
    """真机重启后停在标题页：必须点「点击进入游戏」，不能被兜底吃掉。

    2026-12-29 18:43 的日志：每 3 秒一条 `nav wait UNKNOWN 导航已试遍`，
    而 OCR 文本里明明有「点击进入游戏」—— decide 所有分支都不认它，
    于是走到兜底（返回/关闭/ESC/F2），对标题页完全无效。
    """
    action, state = _decide("UNKNOWN", ["16+", "适龄提示", "点击进入游戏", "CADPA"])
    assert action.kind is N.NavKind.CLICK_TEXT, action
    # 不走 OCR：真机 OCR 框 (960,886) 点不到按钮，改按候选矩形轮换
    assert action.texts == () and action.area == "标题页-进入游戏", action
    assert "标题页" in action.label, action.label
    assert state.title_clicks == 1
    # 连点要能累计，且候选区轮换（OCR 框不准时靠它收敛）
    _, state2 = N.decide("UNKNOWN", ["点击进入游戏"], state)
    assert state2.title_clicks == 2
    action3, _ = N.decide("UNKNOWN", ["点击进入游戏"], state2)
    assert action3.area == "标题页-下沿", action3.area


def test_title_screen_hint_does_not_hijack_in_game_screens() -> None:
    """已经在游戏里时，别把「点击进入游戏」当标题页去点（会误触活动页/大厅）。"""
    action, _ = _decide("UNKNOWN", ["点击进入游戏", "拍卖大亨", "进入房间"])
    assert "标题页" not in action.label, action.label


def test_lidu_misclick_takes_esc_and_counts() -> None:
    action, state = N.decide("UNKNOWN", ["丽都城募", "脆弱点"], N.NavState())
    assert action.kind is N.NavKind.TAP_KEY and action.key == "esc"
    assert state.misclick == 1 and state.esc_steps == 1


def test_quick_manual_chain_prefers_forward_then_tabs() -> None:
    action, _ = _decide("UNKNOWN", ["快捷手册", "迷宫诡域", "暗狱求生", "前往"])
    assert action.kind is N.NavKind.CLICK_TEXT
    assert action.texts == ("前往",) and action.area == "手册-迷宫诡域前往"

    # 「前往」两个字 OCR 掉了也照样点（退到兜底矩形）——afk 的判据里没有"必须看到前往"
    action, _ = _decide("UNKNOWN", ["快捷手册", "迷宫诡域"])
    assert action.texts == ("前往",) and action.area == "手册-迷宫诡域前往"

    action, _ = _decide("UNKNOWN", ["快捷手册", "周期征讨", "作战"])
    assert action.texts == ("周期征讨",)

    # 「作战」页签只有在"确实在手册里"（页签≥2）时才算数，否则只是别处的一个按钮
    action, _ = _decide("UNKNOWN", ["作战", "目标", "日常"])
    assert action.texts == ("作战",)
    action, _ = _decide("UNKNOWN", ["作战", "探索"])
    assert action.texts == ("返回",) and action.label.startswith("兜底")


def test_auction_entry_and_activity_buttons() -> None:
    # 迷宫诡域主界面：右侧有卡片 + hub 锚点词 → 直接点进大厅
    action, _ = _decide("UNKNOWN", ["迷宫诡域", "拍卖大亨", "辉金中枢"])
    assert action.kind is N.NavKind.CLICK_TEXT
    assert action.texts == ("拍卖大亨",) and action.area == "迷宫诡域-拍卖大亨入口"

    # 活动页（没有 hub 锚点词）：先点卡片标题，不再要求锚点
    action, _ = _decide("UNKNOWN", ["活动", "拍卖大亨", "前往参与"])
    assert action.texts == ("拍卖大亨", "迷宫诡域") and action.require_anchor == ""
    # 只有泛化入口时直接点「前往参与」（afk 的做法；锚点要求会把路堵死）
    action, _ = _decide("UNKNOWN", ["活动总览", "前往参与"])
    assert action.texts == ("前往参与",)


def test_unknown_falls_back_in_a_fixed_order_each_step_once() -> None:
    state = N.NavState()
    kinds: list[N.NavKind] = []
    labels: list[str] = []
    for _ in range(10):
        action, state = N.decide("UNKNOWN", [], state)
        kinds.append(action.kind)
        labels.append(action.label)
    # 照 afk：先点「返回」「关闭」（比盲按 ESC 温和），再 ESC×4，再原生回大世界，再 F2
    assert kinds[0] is N.NavKind.CLICK_TEXT and labels[0].endswith("「返回」退回大世界")
    assert kinds[1] is N.NavKind.CLICK_TEXT and labels[1].endswith("「关闭」退回大世界")
    assert kinds[2:6] == [N.NavKind.TAP_KEY] * 4      # ESC 最多四次
    assert kinds[6] is N.NavKind.BACK_TO_WORLD        # 再回大世界兜底
    assert kinds[7] is N.NavKind.TAP_KEY              # 再按 F2
    assert kinds[8] is N.NavKind.WAIT                 # 全试过只等，不再乱按


def test_progress_resets_the_fallback_streak() -> None:
    state = N.NavState(back_clicks=2, esc_steps=4, goto_tried=True, f2_tried=True)
    _, state = N.decide("UNKNOWN", ["快捷手册", "周期征讨"], state)
    assert state == N.NavState()


def test_nav_never_targets_money_actions() -> None:
    """导航文本集与"花钱动作"不相交——点错就是真花游戏币。"""
    forbidden = ("出价", "加价", "确认", "一口价", "购买", "结算领取")
    targets = {
        "拍卖大亨", "前往", "作战", "周期征讨",
        "前往参与", "开始游戏", "进入活动", "立即参与",
        "返回", "关闭",
    }
    assert not (targets & set(forbidden))
    # 反向也验一次：真把这些词喂进去，导航层不会去点它们
    action, _ = N.decide("UNKNOWN", list(forbidden), N.NavState())
    assert action.kind is N.NavKind.CLICK_TEXT    # 不命中入口 → 走兜底「返回」，而不是乱点
    assert not (set(action.texts) & set(forbidden))


def test_plan_text_point_uses_box_center() -> None:
    class Row:
        def __init__(self, text, x, y, w=0, h=0):
            self.text, self.x, self.y, self.w, self.h = text, x, y, w, h

    rows = [Row("快捷手册", 10, 10, 40, 20), Row("拍卖大亨", 100, 200, 60, 30)]
    assert N.plan_text_point(rows, ("拍卖大亨",)) == (130, 215)
    assert N.plan_text_point(rows, ("不存在",)) is None
    assert N.plan_text_point([], ("拍卖大亨",)) is None
    # 宽高缺失时退化成左上角，不抛异常
    assert N.plan_text_point([Row("拍卖大亨", 7, 9)], ("拍卖大亨",)) == (7, 9)


def test_auction_phases_cover_in_match_phases() -> None:
    assert N.IN_MATCH_PHASES <= N.AUCTION_PHASES
    assert "LOBBY" in N.AUCTION_PHASES


def test_event_line_keeps_event_and_field_kinds_apart() -> None:
    line = N.event_line("nav", nav_kind="tap_key", label="按 ESC")
    assert line["kind"] == "nav"
    assert line["nav_kind"] == "tap_key" and line["label"] == "按 ESC"
    assert set(line) == {"ts", "kind", "nav_kind", "label"}


def test_event_line_prefixes_reserved_collisions() -> None:
    """撞上保留键就改名保留，而不是抛异常——日志不该有"这个名字不能用"的隐性规则。"""
    line = N.event_line("nav", kind="tap_key", ts="2026-01-01 00:00:00")
    assert line["kind"] == "nav"
    assert line["f_kind"] == "tap_key"
    assert line["f_ts"] == "2026-01-01 00:00:00"
    assert line["ts"] != "2026-01-01 00:00:00"


def test_event_line_survives_the_old_crash_shape() -> None:
    """真机那次 TypeError 的原始形态：``_log_json("nav", kind=..., ...)``。

    它崩是因为函数签名里已有 ``kind`` 形参；现在组装器照收不误。
    """
    line = N.event_line("nav", kind="tap_key", phase="UNKNOWN", texts=["拍卖大亨"])
    assert line["kind"] == "nav" and line["f_kind"] == "tap_key"
    assert line["phase"] == "UNKNOWN" and line["texts"] == ["拍卖大亨"]


class _Row:
    def __init__(self, text: str, x: int, y: int, w: int = 80, h: int = 24) -> None:
        self.text, self.x, self.y, self.w, self.h = text, x, y, w, h


def test_generic_entry_needs_no_anchor() -> None:
    """真机教训的反面：泛化入口**不**加锚点要求，否则活动页永远点不进去。"""
    action, _ = _decide("UNKNOWN", ["活动总览", "前往"])
    assert action.kind is N.NavKind.CLICK_TEXT
    assert action.require_anchor == "" and action.texts == ("前往",)


def test_world_screen_goto_then_f2() -> None:
    """在大世界：先让一条龙原生导航到「快捷手册-作战」，不行再按 F2。"""
    action, state = N.decide("UNKNOWN", [], N.NavState(), screen="大世界-普通")
    assert action.kind is N.NavKind.GOTO_SCREEN and action.screen == "快捷手册-作战"
    assert state.goto_tried is True
    action, _ = N.decide("UNKNOWN", [], state, screen="大世界-勘域")
    assert action.kind is N.NavKind.TAP_KEY and action.key == "f2"


def test_plan_text_point_near_picks_the_anchored_entry() -> None:
    rows = [
        _Row("丽都城募", 300, 200),
        _Row("前往", 900, 200),      # 丽都城募那一排的「前往」
        _Row("拍卖大亨", 300, 600),
        _Row("前往", 900, 640),      # 拍卖大亨那一排的「前往」← 要的是这个
    ]
    assert N.plan_text_point_near(rows, ("前往",), "拍卖大亨") == (940, 652)


def test_plan_text_point_near_refuses_without_anchor() -> None:
    rows = [_Row("前往", 900, 200)]
    assert N.plan_text_point_near(rows, ("前往",), "拍卖大亨") is None
    # 锚点在，但入口离得太远（另一屏/另一栏）也不许点
    far = [_Row("拍卖大亨", 300, 100), _Row("前往", 900, 900)]
    assert N.plan_text_point_near(far, ("前往",), "拍卖大亨", max_dy=120) is None


def test_three_identical_clicks_retreat_instead_of_clicking_forever() -> None:
    """真机日志：同一句「入口：点「前往」」刷了几十行。三次不换画面就必须退。"""
    state = N.NavState()
    texts = ["活动页", "拍卖大亨", "前往"]
    kinds: list[N.NavKind] = []
    for _ in range(3):
        action, state = N.decide("UNKNOWN", texts, state)
        kinds.append(action.kind)
    assert kinds[0] is N.NavKind.CLICK_TEXT
    assert kinds[1] is N.NavKind.CLICK_TEXT
    assert kinds[2] is N.NavKind.BACK_TO_WORLD       # 第三次直接改走"退回大世界重走"
    assert state.click_streak == 0 and state.last_click_key == ""


def test_click_streak_is_per_entry() -> None:
    """换了入口就重新计数：不是"点满三次就永久放弃"。"""
    state = N.NavState()
    _, state = N.decide("UNKNOWN", ["活动总览", "前往"], state)   # 泛化入口
    assert state.click_streak == 1 and state.last_click_key == "click:前往"
    _, state = N.decide("UNKNOWN", ["贝果计划", "前往参与"], state)  # 换成另一个入口
    assert state.click_streak == 1 and state.last_click_key == "click:前往参与"


def test_lidou_branch_needs_to_dominate_the_screen() -> None:
    """「丽都城募」只是横幅里的一行字时不许按 ESC。

    活动页的横幅同时出现「丽都城募」「前往」「拍卖大亨」；若只凭"文本里含丽都城募"
    就按 ESC，人会在活动页上无限后退，永远进不去（真机日志里那一串
    「活动页：点「前往」→ 退出丽都城募」正是这么来的）。
    """
    action, state = N.decide("UNKNOWN", ["活动页", "丽都城募", "前往", "拍卖大亨"], N.NavState())
    assert action.label != "退出丽都城募", action.label
    assert state.misclick == 0
    # 真的在里面（这一屏只有它）：立刻 ESC，并记一次误点
    action, state = N.decide("UNKNOWN", ["丽都城募", "参与"], N.NavState())
    assert action.label == "退出丽都城募" and action.key == "esc"
    assert state.misclick == 1 and state.esc_steps == 1


def test_main_world_opens_compendium_instead_of_esc() -> None:
    """大世界主界面必须按 F2，不许被「丽都城募」横幅带进无限 ESC。

    2026-12-29 19:08 真机：主界面的活动面板里写着「丽都城募」，规则 ② 每 2 秒
    按一次 ESC，画面纹丝不动，链路彻底卡死。
    """
    main_world = ["代理人", "快捷手册", "仓库", "邮件", "设置", "活动", "丽都城募"]
    # 第一次：走一条龙的原生导航（真机 19:03 证明有效），而不是 F2
    action, state = N.decide("UNKNOWN", main_world, N.NavState())
    assert action.kind is N.NavKind.GOTO_SCREEN, action
    assert action.screen == N.GOTO_QUICK_MANUAL
    assert state.goto_tried is True
    # 原生导航试过仍无效：退回 F2
    action2, _ = N.decide("UNKNOWN", main_world, state)
    assert action2.label == "主界面：按 F2 开快捷手册", action2.label
    assert action2.key == "f2"


def test_activity_page_is_not_taken_for_main_world() -> None:
    """活动页（有「拍卖大亨」）不能被当成主界面去按 F2。"""
    action, _ = N.decide(
        "UNKNOWN", ["活动页", "拍卖大亨", "迷宫诡域", "丽都城募", "前往"], N.NavState()
    )
    assert action.key is None or action.key != "f2", action.label
