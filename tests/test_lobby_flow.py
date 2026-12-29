"""大厅层判据：行结构兼容 + 选角色/选场次/匹配的排序 + 不猜。

两条都来自真机事故：

* `2026-12-29 05:56`：`_capture` 传的是 `OcrRow` 数据类，而 `lobby.py` 按 dict 写成
  `row.get("text")` → `AttributeError: 'OcrRow' object has no attribute 'get'`，整轮失败。
  所以这里**必须用真 OcrRow** 测，不能用 dict 糊过去。
* 同一条日志后面用户还补了一句：角色只能**先选后匹配**，匹配后换不了人。
  于是 `lobby_flow.plan` 的顺序被钉成「选人 → 场次 → 匹配」，一旦出现
  匹配中提示就必须 WAIT，绝不回头碰选人界面。
"""
from __future__ import annotations

from auction_omni import agent as agent_mod
from auction_omni import const, lobby, lobby_flow
from auction_omni.engine.onedragon_vision import OcrRow


def _row(text: str, x: int = 100, y: int = 100, w: int = 120, h: int = 30) -> OcrRow:
    return OcrRow(text=text, x=x, y=y, w=w, h=h)


def test_lobby_accepts_real_ocrrow() -> None:
    """真 OcrRow 必须能进 probe_lobby（真机就炸在这里）。"""
    rows = [
        _row("新贵场 · 拍卖会", 600, 130),
        _row("房间 3 起拍 250,000 剩余 2 席"),
        _row("余额 1,234,567"),
        _row("进入拍卖会"),
    ]
    state = lobby.probe_lobby(rows)

    assert state.arena == "upstart"
    assert state.rooms, "应当解析出至少一张房间卡片"
    assert state.rooms[0].start_bid == 250_000
    assert state.rooms[0].seats_left == 2
    assert state.balance == 1_234_567
    assert state.can_enter is True


def test_lobby_still_accepts_dict_rows() -> None:
    """引擎侧回放/离线用 dict，这条路不能坏。"""
    rows = [{"text": "富豪场"}, {"text": "余额 9,000,000"}]
    state = lobby.probe_lobby(rows)
    assert state.arena == "tycoon"
    assert state.balance == 9_000_000


def test_row_text_ignores_empty_fields() -> None:
    assert lobby.row_text({"raw": "", "text": "大众场"}) == "大众场"
    assert lobby.row_text(_row("叶瞬光")) == "叶瞬光"
    assert lobby.row_text(object()) == ""


def test_agent_detected_from_badges_only() -> None:
    assert agent_mod.detect_equipped(["品类揭示", "剩余 12 秒"]) == "yeshunguang"
    assert agent_mod.detect_equipped(["逐级揭示"]) == "miyabi"
    # 冲突（两个徽章同时出现）→ 认不出，绝不猜
    assert agent_mod.detect_equipped(["品类揭示", "逐级揭示"]) is None
    # 只有名字没有徽章 → 也不认（名字在选人界面到处都是）
    assert agent_mod.detect_equipped(["叶瞬光"]) is None
    assert agent_mod.detect_equipped([]) is None


def test_needs_switch_tristate() -> None:
    assert agent_mod.needs_switch(None, "yeshunguang") is None
    assert agent_mod.needs_switch("yeshunguang", "yeshunguang") is False
    assert agent_mod.needs_switch("miyabi", "yeshunguang") is True
    assert agent_mod.needs_switch("miyabi", "general") is False


def _lobby_state(arena: str = "upstart") -> lobby.LobbyState:
    return lobby.LobbyState(arena=arena, rooms=(lobby.LobbyRoom(index=0, start_bid=250_000),))


def test_char_select_screen_clicks_target_name_first() -> None:
    step = lobby_flow.plan(
        state=_lobby_state(),
        texts=["选择代理人", "叶瞬光", "星见雅", "确认选择"],
        target_agent="yeshunguang",
        arena="upstart",
    )
    assert step.kind is lobby_flow.StepKind.CLICK_TEXT
    assert "叶瞬光" in step.texts
    assert step.costs_money is False


def test_char_select_without_name_confirms_first() -> None:
    step = lobby_flow.plan(
        state=_lobby_state(),
        texts=["选择代理人", "确认选择"],
        target_agent="yeshunguang",
    )
    assert step.kind is lobby_flow.StepKind.CONFIRM
    assert step.costs_money is False


def test_wrong_agent_in_lobby_goes_to_avatar_before_match() -> None:
    step = lobby_flow.plan(
        state=_lobby_state("tycoon"),
        texts=["富豪场", "逐级揭示", "开始匹配"],
        target_agent="yeshunguang",
        arena="tycoon",
    )
    assert step.kind is lobby_flow.StepKind.CLICK_AREA, "角色不对时必须先切人，不能直接匹配"
    assert step.area == const.ROI_LOBBY_AVATAR
    assert step.costs_money is False


def test_matching_screen_never_touches_character() -> None:
    """匹配中只许等：这一条就是用户说的「匹配后换不了人」。"""
    step = lobby_flow.plan(
        state=_lobby_state(),
        texts=["等待其他玩家准备", "品类揭示"],
        target_agent="yeshunguang",
    )
    assert step.kind is lobby_flow.StepKind.WAIT
    assert step.area is None


def test_unknown_arena_clicked_before_match() -> None:
    step = lobby_flow.plan(
        state=_lobby_state("unknown"),
        texts=["拍卖会", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
    )
    assert step.kind is lobby_flow.StepKind.CLICK_TEXT
    assert step.texts[0] == "富豪场"


def test_ready_lobby_matches_last_and_costs_money() -> None:
    step = lobby_flow.plan(
        state=_lobby_state("public"),
        texts=["大众场", "品类揭示", "开始匹配"],
        target_agent="yeshunguang",
        arena="public",
    )
    assert step.kind is lobby_flow.StepKind.MATCH
    assert step.costs_money is True


def test_no_lobby_features_stops_instead_of_guessing() -> None:
    step = lobby_flow.plan(
        state=lobby.LobbyState(arena="unknown"),
        texts=["绝区零", "体力 240"],
        target_agent="yeshunguang",
    )
    assert step.kind is lobby_flow.StepKind.STOP
    assert step.area is None
def test_match_is_blocked_when_balance_unknown():
    """匹配要花门票：余额读不到时只等，不许盲点。"""
    state = lobby.probe_lobby([_row("富豪场"), _row("匹配")])
    step = lobby_flow.plan(
        state=state,
        texts=["富豪场", "匹配", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
        balance_known=False,
    )
    assert step.kind is lobby_flow.StepKind.WAIT
    assert "余额" in step.label
    assert step.costs_money is False


def test_match_proceeds_once_balance_is_known():
    state = lobby.probe_lobby([_row("富豪场"), _row("匹配")])
    step = lobby_flow.plan(
        state=state,
        texts=["富豪场", "匹配", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
        balance_known=True,
    )
    assert step.kind is lobby_flow.StepKind.MATCH
    assert step.costs_money is True


def test_arena_misread_as_public_still_clicks_configured_arena():
    """真机 06:41：三张场次卡同屏，detect_arena 只读到 public。

    判据如果写成 ``arena == "unknown"`` 就永远不点场次，富豪场永远选不上。
    """
    state = lobby.probe_lobby([
        _row("大众场"), _row("新贵场"), _row("富豪场", 800, 600), _row("入场费"),
    ])
    assert state.arena == "public"
    step = lobby_flow.plan(
        state=state,
        texts=["大众场", "新贵场", "富豪场", "入场费", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
        balance_known=True,
    )
    assert step.kind is lobby_flow.StepKind.CLICK_TEXT
    assert "富豪场" in step.texts


def test_match_uses_roi_when_button_has_no_text():
    """「匹配」两字 OCR 读不到：场次就位 + 余额可读时必须能按 ROI 点。"""
    state = lobby.probe_lobby([_row("富豪场"), _row("入场费")])
    step = lobby_flow.plan(
        state=state,
        texts=["富豪场", "入场费", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
        balance_known=True,
    )
    assert step.kind is lobby_flow.StepKind.MATCH
    assert step.texts == ()
    assert step.area == const.ROI_LOBBY_MATCH_BTN
    assert step.costs_money is True


def test_match_is_waited_out_when_balance_unknown():
    """余额不可读时不许点匹配（要花门票），更不许按 ROI 瞎点。"""
    state = lobby.probe_lobby([_row("富豪场"), _row("入场费")])
    step = lobby_flow.plan(
        state=state,
        texts=["富豪场", "入场费", "品类揭示"],
        target_agent="yeshunguang",
        arena="tycoon",
        balance_known=False,
    )
    assert step.kind is lobby_flow.StepKind.WAIT
