"""输入层接线：这两条用例直接盯住真机上炸过的那一类 bug。

真机日志里出现过：

    [auction_omni] 导航异常，降级为等待：NameError("name 'input_helper' is not defined")

原因是 `app.py` 里调了 `input_helper.smart_click_point` 却忘了 `from . import input_helper`：
单测不碰 app 的这些方法，导入冒烟也只 import 不调用，于是三轮真机全部空转。
所以这里补两类判据：

1. **结构判据**：任何模块里用 `xxx.yyy` 形式调用的包内模块，必须在同一文件里被 import；
2. **行为判据**：在被 patch 过的 `_nav_click_point` / `_tap_key` 上真跑一次，
   NameError 会当场冒出来。
"""
from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

PACKAGE_DIR = Path(__file__).resolve().parent.parent
MODULE_STEMS = {
    p.stem for p in PACKAGE_DIR.glob("*.py") if p.stem != "__init__"
} | {p.stem for p in (PACKAGE_DIR / "engine").glob("*.py") if p.stem != "__init__"}


def _iter_source_files():
    for path in list(PACKAGE_DIR.glob("*.py")) + list((PACKAGE_DIR / "engine").glob("*.py")):
        if path.name == "__init__.py":
            continue
        yield path


def _imported_names(tree: ast.AST) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names.add((alias.asname or alias.name.split(".")[0]))
        elif isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name == "*":
                    continue
                names.add(alias.asname or alias.name)
    return names


def _bound_names(tree: ast.AST) -> set[str]:
    """文件里被**绑定**过的名字：参数、赋值、for、with、异常、import、def/class。

    这一步是必需的：`board`、`venue`、`agent`、`server` 这些既是包内模块名，
    也是满地的局部变量名（`board = ...`、`venue = VENUES[...]`），
    不排除就会把正常代码误判成"用了模块却没 import"。
    """
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
            if hasattr(node, "args"):
                args = node.args
                for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
                    names.add(arg.arg)
                if args.vararg is not None:
                    names.add(args.vararg.arg)
                if args.kwarg is not None:
                    names.add(args.kwarg.arg)
        elif isinstance(node, ast.Lambda):
            args = node.args
            for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs]:
                names.add(arg.arg)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            names.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            names.add(node.name)
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            names.update(node.names)
        elif isinstance(node, ast.alias):
            names.add(node.asname or node.name.split(".")[0])
    return names


def test_every_module_reference_is_imported() -> None:
    """`input_helper.foo` 这种写法，`input_helper` 必须在本文件 import 过。

    真机第四轮就是栽在这条上（`NameError: name 'input_helper' is not defined`），
    所以这条判据必须能在**没有游戏环境**（缺 pynput 时也一样）的机器上跑。
    """
    problems: list[str] = []
    for path in _iter_source_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imported = _imported_names(tree)
        bound = _bound_names(tree)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Attribute) or not isinstance(node.value, ast.Name):
                continue
            base = node.value.id
            if base in MODULE_STEMS and base not in imported and base not in bound:
                problems.append(f"{path.name}: 用到 {base}.{node.attr} 但没有 import {base}")
    assert not problems, "\n".join(sorted(set(problems)))


class _FakeController:
    """够用就行的控制器桩：只实现 input_helper 会碰到的那几个方法。"""

    background_mode = False

    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []
        self.keys: list[str] = []
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    # input_helper 需要的
    def screenshot(self):
        return 0.0, self.frame

    def _foreground_click(self, pos, press_time: float = 0.1, pc_alt: bool = False) -> bool:
        self.clicks.append((int(pos.x), int(pos.y)))
        self.frame = np.full((1080, 1920, 3), 7, dtype=np.uint8)  # 让"画面变了"成立
        return True

    def click(self, pos=None, press_time: float = 0.1, pc_alt: bool = False, gamepad_key=None) -> bool:
        return self._foreground_click(pos, press_time)

    def btn_press(self, key: str, press_time: float | None = None) -> None:
        self.keys.append(key)

    def active_window(self) -> None:
        return None


def _fake_app(tmp_path: Path):
    # app.py 经 one_dragon_context 依赖 pynput，而闸门用的 D:\python 没装它；
    # 那台机器上由上面的结构判据兜底，这里按"环境不具备"跳过而不是伪装通过。
    pytest.importorskip("pynput")
    from auction_omni.app import AuctionOmniApp

    app = object.__new__(AuctionOmniApp)
    app.data_dir = tmp_path
    app.ctx = SimpleNamespace(controller=_FakeController())
    app.config = SimpleNamespace(dry_run=False)
    app.ctx_bridge = SimpleNamespace(last_error="")
    app._last_rows = []
    app._last_shape = (1080, 1920)
    app._nav_shots = 999          # 让快照分支直接返回 ""，不依赖 cv2
    app._nav_click_note = ""
    app.events = []

    def _log_json(event: str, **fields) -> None:
        app.events.append((event, fields))

    app._log_json = _log_json
    return app


def test_nav_click_point_really_clicks(tmp_path: Path) -> None:
    from one_dragon.base.geometry.point import Point

    app = _fake_app(tmp_path)
    ok = app._nav_click_point(Point(940, 652), "活动页：点「前往参与」", source="ocr")

    assert ok is True
    assert app.ctx.controller.clicks == [(940, 652)], "坐标必须原样传给前台点击"
    event, fields = app.events[-1]
    assert event == "click_nav"
    assert fields["effect"] is True, "前后帧不同必须判成「已生效」"
    assert fields["mode"], "必须记录走的是哪条点击通路（真机排查全靠它）"
    assert "画面变了" in app._nav_click_note


def test_tap_key_reaches_the_controller(tmp_path: Path) -> None:
    app = _fake_app(tmp_path)
    assert app._tap_key("f2") is True
    assert app.ctx.controller.keys == ["f2"]
    assert app.events[-1][0] == "nav_key"
