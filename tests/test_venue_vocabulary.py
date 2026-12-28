"""场次词表：插件口径（public/upstart/tycoon）与引擎口径（dazhong/xingui/fuhao）。

回归的是真实现场的崩溃：设置页里 arena=upstart，一路传到 engine 的
``OmniConfig.validate()`` 被判 "unknown venue: upstart"，整个应用都建不起来。
根因不是取值错，是**同一维度两套词**没人翻译。这里把两侧的契约钉住。
"""
from __future__ import annotations

import pytest

from auction_omni import const
from auction_omni.engine import config as ecfg


@pytest.mark.parametrize(
    "arena, expect",
    [("public", "dazhong"), ("upstart", "xingui"), ("tycoon", "fuhao")],
)
def test_engine_accepts_plugin_arena_words(arena: str, expect: str) -> None:
    cfg = ecfg.OmniConfig(venue=arena).validate()
    assert cfg.venue == expect


@pytest.mark.parametrize(
    "word, expect",
    [("standard", "dazhong"), ("rich", "fuhao"), ("大众场", "dazhong"), ("富豪", "fuhao")],
)
def test_engine_accepts_alias_words(word: str, expect: str) -> None:
    assert ecfg.OmniConfig(venue=word).validate().venue == expect


def test_engine_rejects_unknown_venue_and_says_what_is_allowed() -> None:
    with pytest.raises(ValueError) as err:
        ecfg.OmniConfig(venue="legendary").validate()
    message = str(err.value)
    assert "unknown venue" in message
    # 报错要能自解释：把两套词都写出来，否则下一个人还得再翻一次代码
    assert "dazhong" in message and "upstart" in message


def test_plugin_to_engine_translation_is_total() -> None:
    assert const.to_engine_venue("public") == "dazhong"
    assert const.to_engine_venue("upstart") == "xingui"
    assert const.to_engine_venue("tycoon") == "fuhao"
    # 中文、拼音别名先各自归一，再翻译（不允许出现 KeyError）
    assert const.to_engine_venue("新贵场") == "xingui"
    assert const.to_engine_venue("dazhong") == "dazhong"
    assert const.to_engine_venue(None) == "xingui"


def test_every_engine_venue_is_reachable_from_plugin_vocabulary() -> None:
    reachable = {const.to_engine_venue(arena) for arena in const.ARENA_BID_STEPS}
    assert reachable == set(ecfg.VENUE_ALIASES.values())
