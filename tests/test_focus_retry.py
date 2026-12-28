"""抢焦点自愈：真机能崩在"自己编了个不存在的方法"上。

事故（2026-12-29 06:38）：`_refocus_game_window` 调了 `self._emit(...)`——
这个类根本没有该方法，AttributeError 冒到一条龙的 `operation.execute`，
整条指令直接「执行出错」。AST 查未导入名抓不到 `self.xxx`，所以这里直接
**用替身跑这段逻辑**：只要它真的能跑完，这类"编造方法"就再也过不了闸门。
"""
from __future__ import annotations

from auction_omni.vision_gate import FrameDiffGate, refocus_game_window


class _Recorder:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def __call__(self, event: str, **fields) -> None:
        self.events.append((event, fields))

    def kinds(self) -> list[str]:
        return [name for name, _ in self.events]


class _Controller:
    def __init__(self) -> None:
        self.calls = 0

    def active_window(self) -> None:
        self.calls += 1


class _BrokenController:
    def active_window(self) -> None:
        raise RuntimeError("UIPI 拦住了抢焦点")


def test_refocus_calls_controller_and_logs():
    controller, log = _Controller(), _Recorder()
    result = refocus_game_window(controller, log_event=log, gate=FrameDiffGate(), streak=6)
    assert result == "ok"
    assert controller.calls == 1
    assert log.kinds() == ["focus_retry"]
    assert log.events[0][1]["streak"] == 6


def test_refocus_swallows_controller_failure():
    """抢焦点失败只记事件，必须照常返回——否则一轮异常就终止整条挂机。"""
    log = _Recorder()
    result = refocus_game_window(_BrokenController(), log_event=log)
    assert result == "failed"
    assert log.kinds() == ["focus_retry", "focus_error"]


def test_refocus_without_controller_is_safe():
    log = _Recorder()
    assert refocus_game_window(None, log_event=log) == "no_controller"
    assert log.kinds() == ["focus_retry"]


def test_refocus_reports_gate_reset_failure_without_raising():
    class _BadGate:
        def reset(self) -> None:
            raise ValueError("boom")

    log = _Recorder()
    assert refocus_game_window(_Controller(), log_event=log, gate=_BadGate()) == "ok"
    assert "focus_reset_error" in log.kinds()
