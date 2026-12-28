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
if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))  # 扫描根：包 auction_omni 在父目录


def check_loader_discovery() -> int:
    """用 OneDragon 自己的加载器证明「面板真会发现这个文件」——**在子进程里验**。

    为什么不能在当前进程验：本脚本为了导入页面已经把插件目录塞进 ``sys.path``，
    那会掩盖真实缺陷。``app_setting_manager`` 用
    ``resolve_module_name(file, source, base_dir)`` 算 dotted 名，DEV/THIRD_PARTY 时
    ``base_dir`` 是 ``plugins/.dev``（不是插件目录），所以只有「插件目录**不在**
    ``sys.path``」的干净进程才能复现：页面里的 ``import auction_omni`` 会
    ModuleNotFoundError，面板静默不出现（2026-12-29 实测形态）。

    判定只认子进程退出码：``0`` 通过 / ``2`` 环境不满足（本脚本返回 2 让上层 skip）/
    其它一律当失败。
    """
    import subprocess

    script = PLUGIN_ROOT / "scripts" / "check_loader_discovery.py"
    if not script.is_file():
        print(f"[skip] 缺少 {script}")
        return 2
    proc = subprocess.run(
        [sys.executable, str(script), "--src", str(ONEDRAGON_SRC)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    for line in (proc.stdout or "").strip().splitlines():
        print(f"  {line}")
    if proc.returncode == 0:
        return 0
    if proc.returncode == 2 and "[skip]" in (proc.stdout or ""):
        return 2
    err = (proc.stderr or "").strip().splitlines()
    if err:
        print(f"  [stderr] {err[-1]}")
    print(f"[loader] 子进程 exit={proc.returncode}")
    return 1


def main() -> int:
    for path in (str(ONEDRAGON_SRC), str(PLUGIN_ROOT)):
        if path not in sys.path:
            sys.path.insert(0, path)

    try:
        from PySide6.QtWidgets import QApplication
    except Exception as exc:  # pragma: no cover - 环境不满足
        print(f"[skip] 没有 PySide6（{exc}）；请用 D:\\zzz\\.venv 的解释器跑")
        return 2

    loader_code = check_loader_discovery()
    if loader_code == 1:
        print("RESULT: LOADER_NOT_DISCOVERABLE")
        return 1
    if loader_code == 2:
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

    # 第二类断言：控件与配置对得上 ≠ 用户看得见、滚得动。
    # 真实现场报过"设置界面是一长串参数、没有滑动面板"，根因是卡片直接摊进 flyout 的
    # 布局、没有 QScrollArea 容器。这里把它变成可执行的判据。
    from PySide6.QtWidgets import QScrollArea

    layout_problems: list[str] = []
    scroll = flyout.findChild(QScrollArea)
    if scroll is None:
        layout_problems.append("没有 QScrollArea：卡片会平铺成一条长串")
    else:
        if not scroll.widgetResizable():
            layout_problems.append("QScrollArea.widgetResizable() 为 False：内容不会随宽度伸缩")
        host = scroll.widget()
        if host is None:
            layout_problems.append("QScrollArea 没有挂内容容器")
        else:
            inside = sum(1 for card in flyout.cards.values() if host.isAncestorOf(card))
            print(f"滚动容器：QScrollArea {scroll.width()}x{scroll.maximumHeight()}，"
                  f"容器内卡片 {inside}/{len(flyout.cards)} 张")
            if inside != len(flyout.cards):
                layout_problems.append(
                    f"只有 {inside}/{len(flyout.cards)} 张卡在滚动容器里（其余的不会被滚动到）"
                )
    for row in layout_problems:
        print("  LAYOUT", row)

    ok = not mismatches and not layout_problems
    print("RESULT:", "ALL MATCH" if ok else "MISMATCH")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
