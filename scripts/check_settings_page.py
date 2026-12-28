"""校验设置弹窗：每张卡片显示的值必须与配置真值一致。

为什么需要它：``AdapterInitMixin.init_with_adapter`` 用 ``QTimer.singleShot(0, ...)``
**异步**套值（见 ``one_dragon_qt/widgets/adapter_init_mixin.py``），所以"刚 init 完就读"
拿到的是控件最小值——那不是配置错，也不是卡片错，是**没跑事件循环**。
这个脚本把顺序写死（build → init_config → processEvents → 逐卡比对），
免得以后再被同一个时序骗一次。

用法（必须在带 Qt 的 OneDragon venv 里跑，pytest 那套 Python 没有 PySide6）::

    D:\\zzz\\.venv\\Scripts\\python.exe scripts\\check_settings_page.py

退出码：``0`` 全部一致 / ``1`` 有卡片与配置不一致 / ``2`` 环境不满足（没有 Qt 或缺文件），
``2`` 不是通过，是"这条判据没跑成"。
"""
from __future__ import annotations

import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
ONEDRAGON_SRC = Path(r"D:\zzz\src")


def main() -> int:
    for path in (str(ONEDRAGON_SRC), str(PLUGIN_ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)

    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - 环境不满足
        print(f"[skip] 没有 PySide6（{exc}）；请用 D:\\zzz\\.venv 的解释器跑")
        return 2

    try:
        from one_dragon_qt.widgets.setting_card.combo_box_setting_card import ComboBoxSettingCard
        from one_dragon_qt.widgets.setting_card.spin_box_setting_card import SpinBoxSettingCardBase
        from one_dragon_qt.widgets.setting_card.switch_setting_card import SwitchSettingCard
        from one_dragon_qt.widgets.setting_card.text_setting_card import TextSettingCard
        import auction_omni_app_setting as page
        from auction_omni.config import AuctionOmniConfig
    except Exception as exc:  # pragma: no cover - 依赖缺失
        print(f"[skip] 导入失败（{type(exc).__name__}: {exc}）")
        return 2

    app = QApplication.instance() or QApplication([])
    config = AuctionOmniConfig(1, "default")

    class _RunContext:
        def get_config(self, app_id, instance_idx, group_id):
            return config

    class _Ctx:
        run_context = _RunContext()
        current_instance_idx = 1

    flyout = page.AuctionOmniSettingsFlyout(_Ctx(), "default")
    flyout.init_config()
    for _ in range(8):  # 让 QTimer.singleShot(0, ...) 的套值真正跑完
        app.processEvents()

    mismatches: list[str] = []
    checked = 0
    for key, card in flyout.cards.items():
        if not hasattr(config, key):
            mismatches.append(f"{key}: 配置里没有同名属性（卡片指向了不存在的字段）")
            continue
        expected = getattr(config, key)
        if isinstance(card, ComboBoxSettingCard):
            index = card.combo_box.currentIndex()
            got = card.combo_box.itemData(index)
        elif isinstance(card, SwitchSettingCard):
            got = card.btn.isChecked()
        elif isinstance(card, SpinBoxSettingCardBase):
            got = card.spin_box.value()
        elif isinstance(card, TextSettingCard):
            got = card.line_edit.text()
        else:
            continue
        checked += 1
        same = got == expected
        if not same and isinstance(expected, float):
            try:
                same = abs(float(got) - expected) < 1e-6
            except (TypeError, ValueError):
                same = False
        if not same:
            mismatches.append(f"{key}: 卡片={got!r} 配置={expected!r}")

    print(f"核对 {checked} 张卡片（共 {len(flyout.cards)} 张），不一致 {len(mismatches)} 处")
    for row in mismatches:
        print("  DIFF", row)
    print("RESULT:", "ALL MATCH" if not mismatches else "MISMATCH")
    return 0 if not mismatches else 1


if __name__ == "__main__":
    sys.exit(main())
