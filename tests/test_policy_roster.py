"""角色名册的判据：12 人齐、别名归一到短名、强度与激进度先验只读不猜。"""
from __future__ import annotations

from types import SimpleNamespace

from auction_omni import policy as P


def _row(text):
    return SimpleNamespace(text=text)


def test_roster_has_twelve_and_aliases_cover_all():
    assert len(P.CHARACTERS) == 12
    for name in P.CHARACTERS:
        assert name in P.CHARACTER_ALIASES, f"{name} 缺别名"
        assert name in P.BASE_SCORE, f"{name} 缺强度先验"
        assert name in P.DEFAULT_PROFILES, f"{name} 缺策略画像"
        assert name in P.CHARACTER_MECHANICS, f"{name} 缺机制说明"
        assert name in P.AGGRESSION, f"{name} 缺激进度先验"


def test_full_names_normalise_to_short_names():
    rows = [_row("叶瞬光"), _row("蕾米埃尔·丹"), _row("艾莲·乔"),
            _row("薇薇安·班希"), _row("妮可·德马拉"), _row("星见·雅"), _row("佩佩")]
    assert P.parse_characters(rows) == ("小光", "蕾米", "艾莲", "薇薇安", "妮可", "雅", "佩洛伊斯")


def test_order_follows_screen_order_not_roster_order():
    found = P.parse_characters([_row("卡芙卡"), _row("雅")])
    assert found == ("卡芙卡", "雅")


def test_prefix_words_are_still_rejected():
    rows = [_row("优雅"), _row("挽昼夜"), _row("小光光")]
    assert P.parse_characters(rows) == ()


def test_aggression_prior_averages_known_and_defaults():
    assert P.aggression_prior(()) == 0.55
    assert P.aggression_prior(("卡芙卡",)) == 0.72
    mixed = P.aggression_prior(("卡芙卡", "雅"))
    assert mixed == round((0.72 + 0.45) / 2, 10)
    assert P.aggression_prior(("不存在的人",)) == 0.55


def test_mechanics_only_for_known_names():
    text = P.mechanics_of(("小光", "未知角色"))
    assert set(text) == {"小光"}
    assert "排空" in text["小光"]
