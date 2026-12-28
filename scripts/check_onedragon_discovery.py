"""按一条龙自己的判据，验"这个插件会不会被扫描到"。

一条龙装插件靠三条硬规则（`one_dragon/utils/plugin_module_loader.py` +
`application_factory_manager.py`），任何一条不满足，**不会报错**——插件就是不出现：

1. 插件目录**第一层**必须同时有工厂文件与常量文件（`factory.py` + `const.py`，
   或旧的 `*_factory.py` / `*_const.py`）。文件在子包里不算。
2. `plugin_dir.name` 必须**等于** `const.APP_ID`（否则 `ImportError: 插件目录名 … 必须等于 APP_ID …`）。
3. 工厂类必须**定义在 factory 模块本身**：`issubclass(ApplicationFactory)` 且
   `attr.__module__ == module_name`。只从别处 import 一个工厂类不算。

本脚本就是把这三条跑一遍；它不启动一条龙、不碰 Qt 主循环，只用到 loader 的纯函数。

退出码：`0` 三条全过（另外顺带验了 const 可导入、plugin.json 可读）
/ `1` 有一条没过 / `2` 环境不满足（缺源码目录或依赖）——`2` 不是通过。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_SRC = Path("D:/zzz/src")


def _fail(msg: str) -> None:
    print(f"[检查和] {msg}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--src", default=str(DEFAULT_SRC),
                    help=f"OneDragon 源码目录（默认 {DEFAULT_SRC}）")
    ap.add_argument("--plugin", default=str(PLUGIN_ROOT),
                    help="插件目录（默认本脚本所在插件的根）")
    args = ap.parse_args(argv)

    src = Path(args.src).resolve()
    plugin_dir = Path(args.plugin).resolve()
    if not (src / "one_dragon").is_dir():
        _fail(f"源码目录里没有 one_dragon/：{src}")
        return 2

    # 只加源码目录与插件目录的**父目录**：一条龙也只用 ensure_sys_path(扫描根)。
    # 故意不加插件目录本身，否则"插件目录在 sys.path 里"这种偶发状态会掩盖规则 1。
    for entry in (str(src), str(plugin_dir.parent)):
        if entry not in sys.path:
            sys.path.insert(0, entry)

    try:
        from one_dragon.base.operation.application.plugin_info import PluginSource
        from one_dragon.base.operation.application.application_factory import ApplicationFactory
        from one_dragon.utils.plugin_module_loader import (
            has_factory_and_const, import_module_from_file, is_const_file,
            is_factory_file, resolve_module_name,
        )
    except Exception as e:  # noqa: BLE001 - 环境不满足就是 2
        _fail(f"导入 one_dragon 失败（{type(e).__name__}: {e}），先确认 --src")
        return 2

    problems: list[str] = []

    # 规则 1：第一层的工厂与常量文件
    ok_rule1 = has_factory_and_const(plugin_dir)
    top_py = sorted(f.name for f in plugin_dir.glob("*.py"))
    factory_files = [n for n in top_py if is_factory_file(n)]
    const_files = [n for n in top_py if is_const_file(n)]
    print(f"[规则1] has_factory_and_const={ok_rule1} factory={factory_files} const={const_files}")
    if not ok_rule1:
        problems.append("插件目录第一层缺 factory.py / const.py（子包里的不算）")
        print("[结果] 未安装：一条龙扫描不到本插件")
        return 1

    factory_file = plugin_dir / factory_files[0]
    const_file = plugin_dir / const_files[0]

    # const 可导入（一条龙会用 dotted name import 它）
    prefix = plugin_dir.name
    try:
        import importlib
        const_module = importlib.import_module(f"{prefix}.{const_file.stem}")
        app_id = str(getattr(const_module, "APP_ID", ""))
        app_name = str(getattr(const_module, "APP_NAME", ""))
        print(f"[const ] {const_module.__name__} APP_ID={app_id!r} APP_NAME={app_name!r}")
    except Exception as e:  # noqa: BLE001
        print(f"[const ] 导入失败: {type(e).__name__}: {e}")
        problems.append("const 模块按 dotted name 导入失败")
        app_id = ""

    # 规则 2：目录名 == APP_ID
    ok_rule2 = bool(app_id) and plugin_dir.name == app_id
    print(f"[规则2] dir_name={plugin_dir.name!r} == APP_ID={ok_rule2}")
    if not ok_rule2:
        problems.append(f"插件目录名 {plugin_dir.name!r} 必须等于 APP_ID {app_id!r}")

    # 规则 3：工厂类定义在 factory 模块里
    resolved = resolve_module_name(factory_file, PluginSource.DEV, plugin_dir.parent)
    if resolved is None:
        problems.append("resolve_module_name 返回 None")
        print("[规则3] resolve_module_name=None")
    else:
        module_name, module_root = resolved
        print(f"[模块  ] module_name={module_name} module_root={module_root}")
        try:
            module = import_module_from_file(factory_file, module_name, module_root, reload=False)
        except Exception as e:  # noqa: BLE001
            problems.append(f"导入工厂模块失败: {type(e).__name__}: {e}")
            print(f"[规则3] 导入失败 {type(e).__name__}: {e}")
        else:
            found = [
                name for name in dir(module)
                if isinstance(getattr(module, name), type)
                and issubclass(getattr(module, name), ApplicationFactory)
                and getattr(module, name) is not ApplicationFactory
                and getattr(getattr(module, name), "__module__", None) == module_name
            ]
            print(f"[规则3] 模块内工厂类={found}")
            if not found:
                problems.append("factory 模块里没有 __module__ 匹配的 ApplicationFactory 子类")

    # 附加：plugin.json 是展示元数据来源，缺了只是显示为空
    manifest = plugin_dir / "plugin.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            print(f"[清单  ] plugin.json version={data.get('version')!r} "
                  f"author={data.get('author')!r}")
        except Exception as e:  # noqa: BLE001
            problems.append(f"plugin.json 解析失败: {type(e).__name__}")
    else:
        problems.append("缺 plugin.json（作者/版本/封面会显示为空）")

    if problems:
        for p in problems:
            print(f"[问题] {p}")
        print("[结果] 未通过")
        return 1

    print("[结果] 三条规则全过：一条龙会把本插件列进插件管理页")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
