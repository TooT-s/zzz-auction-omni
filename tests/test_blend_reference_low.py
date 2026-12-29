"""出价基准：游戏给的整箱区间 → 往中值走一点，不减到区间下沿以下。

真机样本（2026-12-29 20:23）：区间 142,700–858,900、实际箱值 284,100、
对手成交 231,800（赚 +52,300）。旧口径 0.85×142,700=121,295 → 140,000 就放弃。
"""
from __future__ import annotations

from auction_omni import bidding


def test_blend_moves_above_the_floor() -> None:
    # 下沿 + 0.20×(上沿−下沿) = 142,700 + 143,240 = 285,940
    assert bidding.blend_reference_low(142_700, 858_900, 0.20) == 285_940
    # 乘 0.85 后仍高于对手成交价 231,800 → 这一局会跟
    assert int(285_940 * 0.85) > 231_800


def test_blend_never_goes_below_the_model_floor() -> None:
    # 模型下沿更高时，以下沿为准（不能因为混合反而降低）
    assert bidding.blend_reference_low(100_000, 200_000, 0.20, floor=150_000) == 150_000
    # 区间无效 / 不混合 → 退回下沿
    assert bidding.blend_reference_low(100_000, 100_000, 0.20) == 100_000
    assert bidding.blend_reference_low(100_000, 200_000, 0.0) == 100_000
    # 负数/空值不炸
    assert bidding.blend_reference_low(0, 0, 0.2) == 0
