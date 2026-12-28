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


def test_lidu_misclick_takes_esc_and_counts() -> None:
    action, state = N.decide("UNKNOWN", ["丽都城募", "脆弱点"], N.NavState())
    assert action.kind is N.NavKind.TAP_KEY and action.key == "esc"
    assert state.misclick == 1 and state.esc_steps == 1


def test_quick_manual_chain_prefers_forward_then_tabs() -> None:
    action, _ = _decide("UNKNOWN", ["快捷手册", "迷宫诡域", "暗狱求生", "前往"])
    assert action.kind is N.NavKind.CLICK_TEXT
    assert action.texts == ("前往",) and action.area == "手册-迷宫诡域前往"

    action, _ = _decide("UNKNOWN", ["快捷手册", "周期征讨", "作战"])
    assert action.texts == ("周期征讨",)

    action, _ = _decide("UNKNOWN", ["快捷手册", "作战", "探索"])
    assert action.texts == ("作战",)


def test_auction_entry_and_activity_buttons() -> None:
    action, _ = _decide("UNKNOWN", ["迷宫诡域", "拍卖大亨"])
    assert action.kind is N.NavKind.CLICK_TEXT
    assert action.texts == ("拍卖大亨",) and action.area == "迷宫诡域-拍卖大亨入口"

    action, _ = _decide("UNKNOWN", ["活动", "拍卖大亨限时", "前往参与"])
    # 「拍卖大亨」优先于泛化入口：先点确定的那个，别被「前往参与」带到别的活动
    assert action.texts == ("拍卖大亨",)


def test_unknown_falls_back_in_a_fixed_order_each_step_once() -> None:
    state = N.NavState()
    kinds: list[N.NavKind] = []
    for _ in range(8):
        action, state = N.decide("UNKNOWN", [], state)
        kinds.append(action.kind)
    assert kinds[0] is N.NavKind.GOTO_SCREEN          # 先试原生导航
    assert kinds[1:5] == [N.NavKind.TAP_KEY] * 4      # 再 ESC 最多四次
    assert kinds[5] is N.NavKind.BACK_TO_WORLD        # 再回大世界兜底
    assert kinds[6] is N.NavKind.TAP_KEY              # 再按 F2
    assert kinds[7] is N.NavKind.WAIT                 # 全试过只等，不再乱按


def test_progress_resets_the_fallback_streak() -> None:
    state = N.NavState(esc_steps=4, goto_tried=True, f2_tried=True)
    _, state = N.decide("UNKNOWN", ["快捷手册", "作战"], state)
    assert state == N.NavState()


def test_nav_never_targets_money_actions() -> None:
    """导航文本集与"花钱动作"不相交——点错就是真花游戏币。"""
    forbidden = ("出价", "加价", "确认", "一口价", "购买", "结算领取")
    targets = {
        "拍卖大亨", "前往", "作战", "周期征讨",
        "前往参与", "开始游戏", "进入活动", "立即参与",
    }
    assert not (targets & set(forbidden))
    # 反向也验一次：真把这些词喂进去，导航层不会去点它们
    action, _ = N.decide("UNKNOWN", list(forbidden), N.NavState())
    assert action.kind is N.NavKind.GOTO_SCREEN  # 不命中入口 → 走兜底，而不是乱点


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
