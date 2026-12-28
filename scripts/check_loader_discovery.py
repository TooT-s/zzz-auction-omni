"""用 OneDragon 自己的加载器验证「面板会发现这个设置文件」。

为什么必须是**独立进程**：本仓库的 ``check_settings_page.py`` 会为了让页面模块可导入而把
插件目录塞进 ``sys.path``，那会把这里要验的缺陷掩盖掉——真实启动时 ``app_setting_manager``
只 ``ensure_sys_path`` 到 ``base_dir``（DEV/THIRD_PARTY 下是 ``plugins/.dev``，**不是**插件目录），
页面里的 ``import auction_omni`` 就 ModuleNotFoundError，而面板只是"静默不出现"。

所以这里：
* ``sys.path`` 只加 OneDragon 源码目录，**故意不加插件目录**；
* 用 ``resolve_module_name`` + ``import_module_from_file`` 复现管理器的加载路径；
* 断言模块里恰好一个 ``AppSettingProvider`` 子类、且 ``setting_type`` 是 ``FLYOUT``。

用法（带 Qt 的 OneDragon venv）::

    D:\\zzz\\.venv\\Scripts\\python.exe scripts\\check_loader_discovery.py [--src D:\\zzz\\src]

退出码：``0`` 会被发现 / ``1`` 不会（导入失败、provider 数量不对、不是 FLYOUT）/
``2`` 环境不满足（没有 OneDragon 源码或没有 PySide6），``2`` 不是通过。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--src", default=r"D:\zzz\src", help="OneDragon 源码目录（含 one_dragon 与 one_dragon_qt）")
    args = parser.parse_args()

    src = Path(args.src)
    if not (src / "one_dragon_qt").is_dir():
        print(f"[skip] 找不到 {src / 'one_dragon_qt'}：请用 --src 指定 OneDragon 源码目录")
        return 2
    sys.path.insert(0, str(src))  # 只加源码目录，故意不加插件目录
    sys.path.insert(0, str(PLUGIN_ROOT.parent))  # 一条龙还会 ensure_sys_path(扫描根)
    # 调用方的 PYTHONPATH 可能已经带上插件目录（gate 就这么干的），那会把缺陷掩盖掉：
    # 这里显式剔除，保证"插件目录不在 sys.path"这个前提成立。
    sys.path = [p for p in sys.path if Path(p or ".").resolve() != PLUGIN_ROOT]

    try:
        from one_dragon.base.operation.application.plugin_info import PluginSource
        from one_dragon.utils.plugin_module_loader import (
            ensure_sys_path,
            import_module_from_file,
            resolve_module_name,
        )
        from one_dragon_qt.services.app_setting.app_setting_provider import (
            AppSettingProvider,
            SettingType,
        )
    except Exception as exc:
        print(f"[skip] 加载器/PySide6 导入失败（{type(exc).__name__}: {exc}）")
        return 2

    setting_file = PLUGIN_ROOT / "auction_omni_app_setting.py"
    if not setting_file.is_file():
        print(f"[fail] 找不到 {setting_file}")
        return 1

    source = PluginSource.DEV
    base_dir = PLUGIN_ROOT.parent  # plugins/.dev
    resolved = resolve_module_name(setting_file, source, base_dir)
    if resolved is None:
        print("[fail] resolve_module_name 返回 None（管理器会 log.warning 后跳过）")
        return 1
    module_name, module_root = resolved
    ensure_sys_path(base_dir)

    try:
        module = import_module_from_file(setting_file, module_name, module_root)
    except Exception as exc:
        print(f"[fail] 导入失败 module={module_name}：{type(exc).__name__}: {exc}")
        print("       这会让设置面板静默不出现；检查页面模块顶部是否按 __file__ 补了 sys.path")
        return 1

    found = [
        getattr(module, name)
        for name in dir(module)
        if isinstance(getattr(module, name), type)
        and issubclass(getattr(module, name), AppSettingProvider)
        and getattr(module, name) is not AppSettingProvider
        and getattr(getattr(module, name), "__module__", None) == module_name
    ]
    if len(found) != 1:
        print(f"[fail] provider 子类应为 1 个，实际 {len(found)} 个：{[c.__name__ for c in found]}")
        return 1

    provider = found[0]()
    print(f"[loader] {setting_file.name} → {module_name}，provider={type(provider).__name__}，app_id={provider.app_id!r}")
    if provider.setting_type is not SettingType.FLYOUT:
        print(f"[fail] setting_type={provider.setting_type!r}（应为 FLYOUT，否则不会弹窗）")
        return 1
    print(f"[loader] setting_type=FLYOUT，弹窗类 {provider.get_setting_cls().__name__}")
    print("RESULT: DISCOVERABLE")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
