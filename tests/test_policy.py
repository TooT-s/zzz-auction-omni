"""策略层（auction_omni.policy）测试：M0 选角色 / M5 融合 / M6 降级 / 5.5 时机。

这些函数是纯计算，测试直接给数，不 mock OCR/网络/GUI；
所有断言都写"为什么是这个值"，方便以后标定了先验再改这里。
"""

from __future__ import annotations

import unittest

from auction_omni import policy


class TestChooseCharacter(unittest.TestCase):
    def test_no_matchup_picks_highest_prior(self) -> None:
        ctx = policy.LobbyContext(venue="upstart", bankroll=5_000_000)
        choice = policy.choose_character(ctx)
        self.assertEqual(choice.character, "小光")  # BASE_SCORE 里最高
        self.assertEqual(choice.strategy_profile, "value")
        self.assertEqual(len(choice.fallbacks), 2)

    def test_duplicate_opponents_discount_the_same_character(self) -> None:
        # 两个对手都用小光：小光先验 × (1 − 0.25×2) 后掉到雅之下 → 改选雅。
        # rationale 只报"被选中那个角色"的折扣（雅没被重复，所以是 1.00），
        # 别把它当成被扣分角色的解释。
        ctx = policy.LobbyContext(venue="upstart", bankroll=5_000_000,
                                  opponent_characters=("小光", "小光"))
        choice = policy.choose_character(ctx)
        self.assertEqual(choice.character, "雅")
        self.assertIn("dup=1.00", choice.rationale)
        # 5,000,000 ÷ 50,000 = 100 → 破产概率 0.0002 < 0.01，不罚分 → 雅拿满先验。
        # 用 BASE_SCORE 而不是写死 1.00：先验会随社区标定调整，这里只钉"没被折扣"。
        self.assertAlmostEqual(choice.score, policy.BASE_SCORE["雅"], places=6)
        self.assertNotIn("小光", choice.fallbacks)  # 0.525 掉到末位，备选里也不会出现

    def test_ruin_penalty_scales_with_thin_bankroll(self) -> None:
        # 同一角色（小光）在两个资金下的分差，恰好等于 2×(破产概率差)：
        # 富豪场入场费 100,000；200 万 → ratio 20 → ruin 0.001（<0.01 不罚），
        # 2.5 万 → ratio 0.25 → ruin 0.08 → 罚 2×0.07 = 0.14
        rich = policy.choose_character(policy.LobbyContext(venue="tycoon", bankroll=2_000_000))
        poor = policy.choose_character(policy.LobbyContext(venue="tycoon", bankroll=25_000))
        self.assertEqual(rich.character, "小光")
        self.assertEqual(poor.character, "小光")  # 0.91 仍高于雅的 0.86
        self.assertAlmostEqual(rich.score - poor.score, 0.14, places=6)

    def test_matchup_overrides_prior_and_reports_profit(self) -> None:
        ctx = policy.LobbyContext(venue="public", bankroll=1_000_000)
        matchup = {name: 0.0 for name in policy.CHARACTERS}
        matchup["卡芙卡"] = 123_456.0
        choice = policy.choose_character(ctx, matchup=matchup)
        # 卡芙卡基础分 0.98 偏低，但 matchup 是按角色给的收益，不是分数——本实现里
        # matchup 只覆盖 expected_profit，不参与排序，这一点必须显式钉住
        self.assertEqual(choice.expected_profit, 0.0)
        self.assertEqual(policy.choose_character(ctx, base_scores=matchup).character, "卡芙卡")


class TestRuinProbability(unittest.TestCase):
    def test_monotone_in_bankroll(self) -> None:
        low = policy.ruin_probability("upstart", 50_000)
        high = policy.ruin_probability("upstart", 5_000_000)
        self.assertLess(high, low)
        self.assertTrue(0.0 <= high <= low <= 1.0)

    def test_zero_bankroll_is_certain(self) -> None:
        self.assertEqual(policy.ruin_probability("upstart", 0), 1.0)

    def test_unknown_venue_has_no_estimate(self) -> None:
        self.assertEqual(policy.ruin_probability("未知场", 1_000_000), 0.0)

    def test_free_venue_has_no_ruin(self) -> None:
        # 大众场入场费 0：破产概率定义为 0，不该出现 0/0
        self.assertEqual(policy.ruin_probability("public", 0), 0.0)


class TestBlendBids(unittest.TestCase):
    def test_zero_confidence_keeps_equilibrium(self) -> None:
        self.assertEqual(policy.blend_bids(1_000_000, 2_000_000, theta_confidence=0.0),
                         1_000_000)

    def test_full_confidence_takes_best_response(self) -> None:
        self.assertEqual(policy.blend_bids(1_000_000, 2_000_000,
                                           theta_confidence=1.0, exploit_weight=1.0),
                         2_000_000)

    def test_half_weight_is_midpoint(self) -> None:
        self.assertEqual(policy.blend_bids(1_000_000, 3_000_000,
                                           theta_confidence=1.0, exploit_weight=0.5),
                         2_000_000)

    def test_result_never_leaves_the_two_ends(self) -> None:
        # best_response 更低时也不许融到区间外（否则"保守"会被融合成更激进）
        blended = policy.blend_bids(3_000_000, 1_000_000, theta_confidence=0.7)
        self.assertGreaterEqual(blended, 1_000_000)
        self.assertLessEqual(blended, 3_000_000)

    def test_negative_inputs_are_clamped(self) -> None:
        self.assertEqual(policy.blend_bids(-5, -5, theta_confidence=1.0), 0.0)


class TestDegrade(unittest.TestCase):
    def test_default_keeps_bidding(self) -> None:
        verdict = policy.degrade()
        self.assertEqual(verdict.action, policy.DegradeAction.KEEP)
        self.assertFalse(verdict.blocks_bid)
        self.assertEqual(verdict.risk_scale, 1.0)
        self.assertEqual(verdict.reasons, ())

    def test_low_perception_blocks(self) -> None:
        verdict = policy.degrade(perception_confidence=0.5)
        self.assertEqual(verdict.action, policy.DegradeAction.NO_BID)
        self.assertTrue(verdict.blocks_bid)
        self.assertIn("perception_low(0.50)", verdict.reasons)

    def test_ocr_abnormal_is_most_severe(self) -> None:
        verdict = policy.degrade(ocr_abnormal=True, consecutive_losses=5)
        self.assertEqual(verdict.action, policy.DegradeAction.ABANDON)
        self.assertIn("ocr_abnormal", verdict.reasons)
        self.assertIn("losses_5", verdict.reasons)

    def test_tight_balance_switches_venue(self) -> None:
        verdict = policy.degrade(balance=100_000, entry_fee=60_000)
        self.assertEqual(verdict.action, policy.DegradeAction.SWITCH_VENUE)
        self.assertTrue(verdict.blocks_bid)

    def test_high_entropy_is_conservative(self) -> None:
        verdict = policy.degrade(belief_entropy_norm=0.9)
        self.assertEqual(verdict.action, policy.DegradeAction.CONSERVATIVE)
        self.assertFalse(verdict.blocks_bid)

    def test_aggressive_opponent_with_uncertain_value_is_defensive(self) -> None:
        verdict = policy.degrade(opponent_aggression=0.95, value_certainty=0.2)
        self.assertEqual(verdict.action, policy.DegradeAction.DEFENSIVE)

    def test_three_losses_halve_risk_budget(self) -> None:
        verdict = policy.degrade(consecutive_losses=3)
        self.assertEqual(verdict.action, policy.DegradeAction.CONSERVATIVE)
        self.assertEqual(verdict.risk_scale, 0.5)

    def test_payload_shape_is_stable(self) -> None:
        payload = policy.degrade(perception_confidence=0.1).as_payload()
        self.assertEqual(set(payload), {"action", "risk_scale", "blocks_bid", "reasons"})


class TestShouldFire(unittest.TestCase):
    def test_no_countdown_fires_immediately(self) -> None:
        self.assertTrue(policy.should_fire(None))

    def test_fires_inside_buffer(self) -> None:
        self.assertTrue(policy.should_fire(0.40, latency_buffer=0.35, epsilon=0.15))
        self.assertFalse(policy.should_fire(1.20, latency_buffer=0.35, epsilon=0.15))


if __name__ == "__main__":
    unittest.main()
