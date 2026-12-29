"""结算面板可信度判据：宁可少记，不可记错；但也不能把能读到的局全丢掉。"""

import importlib.util
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

_spec = importlib.util.spec_from_file_location("auction_omni_accounting_under_test", PLUGIN_DIR / "accounting.py")
assert _spec and _spec.loader
_mod = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

credible = _mod.panel_is_credible


def test_real_settlement_is_credible():
    # 真机 20:21 的最终读法：箱值 284,100 / 获拍者花费 231,800
    assert credible(284100, 231800) is True


def test_mid_animation_243_is_rejected():
    # 同一局动画中段被读成 243 / 243 —— 就是这一条把账记错了
    assert credible(243, 243) is False
    assert credible(2500, 243) is False


def test_opponent_overbid_still_credible():
    # 真机 20:56：箱值 268,800 / 对手 363,800（差 1.35 倍，正常）
    assert credible(268800, 363800) is True


def test_box_only_is_credible_when_positive():
    assert credible(600000, None) is True
    assert credible(0, None) is False
    assert credible(None, None) is False


def test_order_of_magnitude_gap_is_rejected():
    # 箱值只有花费的 1/10 以下：一定是把某个中间帧当成了箱值
    assert credible(30000, 400000) is False
    assert credible(40000, 400000) is True


def test_spend_below_floor_is_rejected():
    assert credible(284100, 500) is False
