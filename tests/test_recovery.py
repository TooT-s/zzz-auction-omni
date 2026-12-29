"""恢复导航：优先级、幂等键、阈值。"""
from __future__ import annotations

from auction_omni import recovery


def test_needs_human_beats_everything():
    plan = recovery.plan_recovery("LOBBY", ["预测器尚未激活，请填写消息码", "房间解散"])
    assert plan.action is recovery.Recovery.STOP
    assert "未激活" in plan.reason


def test_bankrupt_stops_instead_of_clicking():
    plan = recovery.plan_recovery("FINAL_BID", ["余额不足，无法出价"])
    assert plan.action is recovery.Recovery.STOP


def test_modal_is_dismissed_before_room_errors():
    plan = recovery.plan_recovery("LOBBY", ["房间不存在", "确定"])
    assert plan.action is recovery.Recovery.DISMISS_MODAL


def test_spend_dialog_never_clicked_by_recovery_layer():
    """花钱类按钮必须 STOP：恢复层没有资格替用户付款。

    反例边界：「确定」单独出现只是普通提示框的 OK（见上一条），
    一旦同屏出现「购买/支付/发起」就必须停手，不能被当成可安全关闭。
    """
    for words in (["购买线索"], ["确认支付"], ["确定", "购买"], ["发起", "确认"]):
        plan = recovery.plan_recovery("CLUE_BUY", words)
        assert plan.action is recovery.Recovery.STOP, words
        assert "人工确认" in plan.reason


def test_kicked_and_room_error_both_return_to_lobby():
    for text in ("你已被请离房间", "房间不存在", "房间已结束"):
        plan = recovery.plan_recovery("CLUE_BUY", [text])
        assert plan.action is recovery.Recovery.RETURN_LOBBY
        assert plan.is_action is True


def test_overlay_only_closes_outside_match_phases():
    plan = recovery.plan_recovery("SETTLEMENT", ["规则说明"])
    assert plan.action is recovery.Recovery.CLOSE_OVERLAY
    # 局内出现"继续"字样不代表有浮层（按钮本身就叫继续），不应触发关闭
    plan2 = recovery.plan_recovery("FINAL_BID", ["继续"])
    assert plan2.action is recovery.Recovery.NONE


def test_unknown_streak_and_stuck_thresholds():
    assert recovery.plan_recovery("UNKNOWN", [], unknown_streak=8).action is recovery.Recovery.STOP
    assert recovery.plan_recovery("MATCHING", [], stuck_seconds=200).action is recovery.Recovery.RETURN_LOBBY
    assert recovery.plan_recovery("MATCHING", [], stuck_seconds=10).action is recovery.Recovery.NONE


def test_key_is_stable_for_same_frame():
    a = recovery.plan_recovery("LOBBY", ["确定"])
    b = recovery.plan_recovery("LOBBY", ["确定"])
    c = recovery.plan_recovery("LOBBY", ["知道了"])
    assert a.key == b.key and a.key != c.key
