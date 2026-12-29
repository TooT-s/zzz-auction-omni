"""巡检判据：余额缺失只阻塞"花钱阶段"。

真机事故（2026-12-29）：大厅顶部余额 OCR 失败，旧版 `classify` 对所有阶段
一律返回 WAIT，于是整条指令卡在「余额不可读」，连「选场次、点匹配」都不做。
这组判据把"该阻塞谁、不该阻塞谁"钉死，避免下次又被一刀切改回去。
"""
from __future__ import annotations

from auction_omni import watchdog


def test_balance_missing_blocks_only_bidding_by_default():
    """默认口径：余额读不到 → 只禁出价，不禁买线索。

    曾经的实现把 CLUE_BUY/CLUE_AUCTION/PUBLIC_CLUE 一起冻住，真机证据是
    62 条 clue_none —— 线索帧全死在这道闸上，而线索本身有单卡上限与本局
    累计上限两道封顶。旧口径保留在 balance_backoff_blocks_buy 开关后面。
    """
    for phase in ("FINAL_BID", "CLUE_AUCTION"):
        verdict = watchdog.classify(phase, balance_missing=True)
        assert verdict.recovery is watchdog.Recovery.WAIT, phase
        assert "余额" in verdict.reason, phase
    for phase in ("CLUE_BUY", "PUBLIC_CLUE"):
        verdict = watchdog.classify(phase, balance_missing=True)
        assert verdict.recovery is watchdog.Recovery.CONTINUE, phase


def test_balance_missing_blocks_buying_when_switch_is_on():
    for phase in ("FINAL_BID", "CLUE_AUCTION", "CLUE_BUY", "PUBLIC_CLUE"):
        verdict = watchdog.classify(phase, balance_missing=True, blocks_buy=True)
        assert verdict.recovery is watchdog.Recovery.WAIT, phase
        assert "余额" in verdict.reason, phase


def test_balance_missing_does_not_stall_lobby():
    """大厅/选人/进场不花钱：余额读不到也必须继续跑，否则永远走不到匹配。"""
    for phase in ("LOBBY", "MATCH_READY", "CHARACTER_SELECT", "VENUE_LOCKED"):
        verdict = watchdog.classify(phase, balance_missing=True)
        assert verdict.recovery is watchdog.Recovery.CONTINUE, phase


def test_lobby_with_balance_readable_is_plain_continue():
    verdict = watchdog.classify("LOBBY")
    assert verdict.recovery is watchdog.Recovery.CONTINUE
    assert verdict.reason == "ok"


def test_unknown_phase_still_escalates_after_twelve_rounds():
    """回归保护：余额改动不许顺手放松"认不出画面"的升级逻辑。"""
    assert watchdog.classify("UNKNOWN", unknown_streak=3).recovery is watchdog.Recovery.WAIT
    assert watchdog.classify("UNKNOWN", unknown_streak=12).recovery is watchdog.Recovery.BACK_TO_LOBBY


def test_kick_and_room_error_outrank_balance():
    assert watchdog.classify("LOBBY", ["请重新登录"], balance_missing=True).recovery is watchdog.Recovery.STOP
    assert watchdog.classify("LOBBY", ["房间不存在"], balance_missing=True).recovery is watchdog.Recovery.BACK_TO_LOBBY
