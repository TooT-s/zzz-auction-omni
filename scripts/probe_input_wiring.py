"""用**游戏 venv** 真调一次 `_nav_click_point` / `_tap_key`（输入层接线探针）。

为什么需要它：`D:\python`（闸门用的解释器）没装 pynput，而 `app.py` 经 one_dragon
依赖它，所以 pytest 里的两条行为判据只能 skip，靠 `tests/test_input_wiring.py` 的
AST 结构判据兜底。结构判据能抓到「用了模块却没 import」，抓不到「import 了却传错参数」。
这个探针补上后半段：它跑在装得下 app 的 venv 里，喂一个假 controller，
检查坐标与按键有没有真的走到输入层。

用法（路径按自己机器改）：

    D:\\zzz\\.venv\\Scripts\\python.exe scripts\\probe_input_wiring.py

退出码：0 全过 / 1 有断言失败（打印细节）。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

import numpy as np

# 这两条按自己的安装目录改：src 是 OneDragon 主体，plugins 的父目录是 .dev
sys.path[:0] = [r"D:\zzz\src", r"D:\zzz\plugins\.dev"]

from one_dragon.base.geometry.point import Point  # noqa: E402

from auction_omni import input_helper  # noqa: E402
from auction_omni.app import AuctionOmniApp  # noqa: E402


class FakeController:
    """只实现 input_helper 会碰到的方法，并记录点击/按键。"""

    background_mode = False

    def __init__(self) -> None:
        self.clicks: list[tuple[int, int]] = []
        self.keys: list[str] = []
        self.frame = np.zeros((1080, 1920, 3), dtype=np.uint8)

    def screenshot(self):
        return 0.0, self.frame

    def _foreground_click(self, pos, press_time: float = 0.1, pc_alt: bool = False) -> bool:
        self.clicks.append((int(pos.x), int(pos.y)))
        self.frame = np.full((1080, 1920, 3), 7, dtype=np.uint8)
        return True

    def click(self, pos=None, press_time: float = 0.1, pc_alt: bool = False, gamepad_key=None) -> bool:
        return self._foreground_click(pos, press_time)

    def btn_press(self, key: str, press_time: float | None = None) -> None:
        self.keys.append(key)

    def active_window(self) -> None:
        return None


def build_app(tmp: Path) -> AuctionOmniApp:
    app = object.__new__(AuctionOmniApp)
    app.data_dir = tmp
    app.ctx = SimpleNamespace(controller=FakeController())
    app.config = SimpleNamespace(dry_run=False)
    app.ctx_bridge = SimpleNamespace(last_error="")
    app._last_rows = []
    app._last_shape = (1080, 1920)
    app._nav_shots = 999
    app._nav_click_note = ""
    app.events = []

    def _log_json(event: str, **fields) -> None:
        app.events.append((event, fields))

    app._log_json = _log_json
    return app


def main() -> int:
    failures: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        app = build_app(Path(tmp))
        ok = app._nav_click_point(Point(940, 652), "活动页：点「前往参与」", source="ocr")
        if ok is not True:
            failures.append(f"_nav_click_point 返回 {ok!r}，期望 True")
        if app.ctx.controller.clicks != [(940, 652)]:
            failures.append(f"点击坐标没到输入层：{app.ctx.controller.clicks}")
        event, fields = app.events[-1]
        if event != "click_nav":
            failures.append(f"事件名 {event!r}，期望 click_nav")
        if fields.get("effect") is not True:
            failures.append(f"前后帧不同却没判生效：effect={fields.get('effect')!r}")
        if not fields.get("mode"):
            failures.append("click_nav 事件缺 mode 字段（真机排查要用）")

        app2 = build_app(Path(tmp))
        if app2._tap_key("f2") is not True:
            failures.append("_tap_key('f2') 返回非 True")
        if app2.ctx.controller.keys != ["f2"]:
            failures.append(f"按键没到输入层：{app2.ctx.controller.keys}")
        if app2.events[-1][0] != "nav_key":
            failures.append(f"按键事件名 {app2.events[-1][0]!r}，期望 nav_key")

    if failures:
        print("PROBE FAIL")
        for line in failures:
            print(f"  - {line}")
        return 1
    print(f"PROBE OK  click_mode={input_helper.LAST_CLICK_MODE!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
