"""大厅层：场次识别、房间解析、保守选房。"""
from __future__ import annotations

from auction_omni import const, lobby


def _row(text: str) -> dict:
    return {"raw": text, "text": text}


def test_detect_arena_uses_aliases_and_refuses_to_guess():
    assert lobby.detect_arena([_row("新贵拍卖会 剩余 3 分钟")]) == const.canonical_arena("upstart")
    assert lobby.detect_arena([_row("富豪拍卖会")]) == const.canonical_arena("tycoon")
    assert lobby.detect_arena([_row("某个不认识的界面")]) == "unknown"


def test_parse_rooms_extracts_start_bid_and_seats():
    rows = [_row("房间 3 起拍 250,000 剩余 2 席"), _row("房间 4 起拍 500,000 剩余 0 席")]
    rooms = lobby.parse_rooms(rows)
    assert [r.start_bid for r in rooms] == [250_000, 500_000]
    assert [r.seats_left for r in rooms] == [2, 0]
    assert rooms[0].evidence == ("房间 3 起拍 250,000 剩余 2 席",)


def test_probe_lobby_reads_balance_and_enter_button():
    rows = [_row("大众拍卖会"), _row("余额 1,200,000 硬币"), _row("进入")]
    state = lobby.probe_lobby(rows)
    assert state.arena == const.canonical_arena("public")
    assert state.balance == 1_200_000
    assert state.can_enter is True


def test_select_room_refuses_when_arena_unknown():
    state = lobby.LobbyState(arena="unknown", rooms=(lobby.LobbyRoom(index=0, start_bid=100_000),))
    room, why = lobby.select_room(state, unit_value=500_000)
    assert room is None
    assert "场次未确认" in why


def test_select_room_picks_highest_margin_and_skips_expensive():
    rooms = (
        lobby.LobbyRoom(index=0, start_bid=100_000, seats_left=3),
        lobby.LobbyRoom(index=1, start_bid=900_000, seats_left=3),
        lobby.LobbyRoom(index=2, start_bid=120_000, seats_left=3),
    )
    state = lobby.LobbyState(arena="upstart", rooms=rooms, balance=1_000_000)
    room, why = lobby.select_room(state, available=1_000_000, unit_value=200_000, seats=4)
    assert room is not None
    # 期望毛利 = 200000*0.72*4 - 起拍*1.35，起拍越低毛利越高 → 应选 #0
    assert room.index == 0
    assert "毛利下界" in why


def test_select_room_respects_min_margin_and_budget():
    rooms = (lobby.LobbyRoom(index=0, start_bid=100_000), lobby.LobbyRoom(index=1, start_bid=50_000))
    state = lobby.LobbyState(arena="upstart", rooms=rooms, balance=60_000)
    # 预算 60k 只够 #1；但 unit_value 太小算不出正毛利 → 一个都不能进
    room, why = lobby.select_room(state, unit_value=10_000, min_margin=0)
    assert room is None
    assert "毛利下界" in why or "起拍" in why


def test_expected_margin_returns_none_without_numbers():
    assert lobby.expected_margin(lobby.LobbyRoom(index=0), unit_value=100_000) is None
    assert lobby.expected_margin(lobby.LobbyRoom(index=0, start_bid=1000), unit_value=0) is None
