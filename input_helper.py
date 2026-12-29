"""高可靠前后台自适应输入（点击 / 按键）。

这份文件的每一条都是 Unity 的行为约束，不是风格偏好——从
``auction_afk/input_helper.py`` 学来的实测结论：

1. 游戏在**前台**时，即使一条龙开着后台模式（``background_mode=True``），也**必须**
   走真实前台点击（``_foreground_click``），绝不能用 ``PostMessage(lparam=0)``：
   Unity 会忽略后台消息，表现就是"光标停在按钮上、没有点击音、按钮没反应"。
   这正是本插件早先"日志写已点、游戏里什么都没发生"的原因。
2. 游戏在**后台**时，Unity 的 UI 命中检测读的是系统光标位置（``GetCursorPos``），
   所以发消息前要先把光标移到按钮上、带准确的客户区坐标 ``lparam=(cy<<16)|cx``、
   按下 200 ms、抬起后再停 80 ms，并在 ``finally`` 里把光标归位，避免长期抢鼠标。
3. 按键：前台用 ``btn_press(key, press_time=0.08)``（``btn_tap`` 是 0 ms，Unity 会丢 F2）；
   后台虚拟手柄模式里键盘键名会 ``KeyError``，必须先映射成 GamepadAction
   （``f2 -> compendium``）；``esc`` **不要**映射到 ``menu``（大世界按 menu 会开菜单）。

坐标口径：调用方一律传 **1920x1080 基准**的 ``Point``，换算由
``game_win.get_scaled_game_pos`` 完成；本模块再对 DPI / 客户区尺寸做一次校正。
"""
from __future__ import annotations

import contextlib
import time
from typing import TYPE_CHECKING, Any

from one_dragon.utils.log_utils import log

if TYPE_CHECKING:  # pragma: no cover
    from one_dragon.base.geometry.point import Point

try:  # pragma: no cover - 非 Windows 环境没有 pywin32
    import win32api
    import win32con
    import win32gui

    _WIN32_AVAILABLE = True
except Exception:  # pragma: no cover
    win32api = win32con = win32gui = None  # type: ignore[assignment]
    _WIN32_AVAILABLE = False


_VK_MAP: dict[str, int] = {
    "f2": 0x71,
    "esc": 0x1B,
    "escape": 0x1B,
    "space": 0x20,
    "enter": 0x0D,
}

#: 一条龙后台模式用的是虚拟手柄，键盘键名要先映射成 GamepadAction。
#: ``esc`` 故意不在表里：大世界按 menu 会打开菜单，ESC 一律走真实键盘/虚拟按键。
OD_BG_GAMEPAD_ACTION_MAP: dict[str, str] = {"f2": "compendium"}
#: 上一次点击实际走的通路（给日志用）。真机上"点了没反应"最常见的分岔就是它：
#: ``OD_FG*`` = 前台真点击（Unity 才认）；``OD_BG*`` = 后台消息投递（可能被忽略）。
LAST_CLICK_MODE = ""


def is_game_foreground(ctx: Any) -> bool:
    """游戏窗口是否处于系统前台（含"前台窗口是它的子窗口"这种情况）。"""
    if not _WIN32_AVAILABLE:
        return True
    try:
        hwnd = ctx.controller.game_win.get_hwnd()
        if not hwnd:
            return False
        fg = win32gui.GetForegroundWindow()
        if fg == hwnd:
            return True
        return win32gui.GetAncestor(fg, win32con.GA_ROOT) == hwnd
    except Exception:
        return True


def force_game_foreground(ctx: Any) -> bool:
    """把游戏窗口真正切到前台（按键会被系统投给前台窗口，光 active_window 不够）。

    2026-12-29 19:12 真机：主界面按 F2 只出现 `press=0.08s` 指示、手册没开——因为
    当时前台窗口是一条龙 GUI，键盘事件全被它吃掉。点击之所以「有时候生效」是因为
    合成点击会顺带把游戏激活；按键没有这个副作用。
    """
    if not _WIN32_AVAILABLE:
        return True
    try:
        hwnd = ctx.controller.game_win.get_hwnd()
        if not hwnd:
            return False
        if is_game_foreground(ctx):
            return True
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.2)
        # 1) 直接 SetForegroundWindow；2) 失败时用 ALT 键打破前台锁再试
        win32gui.SetForegroundWindow(hwnd)
        time.sleep(0.12)
        if is_game_foreground(ctx):
            return True
        with contextlib.suppress(Exception):
            win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
            win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
            time.sleep(0.05)
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.12)
        if is_game_foreground(ctx):
            return True
        # 3) 最后一条：TOPMOST 脉冲。真机 20:12 的角色是"一条龙窗口在最上层"，
        #    它不属于我们的进程（提权后是独立窗口），SetForegroundWindow 成功也没用：
        #    键盘/鼠标落点仍被它吃掉。先置顶游戏再取消置顶，能把 z 序翻过来。
        with contextlib.suppress(Exception):
            win32gui.SetWindowPos(
                hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
            time.sleep(0.06)
            win32gui.SetWindowPos(
                hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
                win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_SHOWWINDOW,
            )
            win32gui.SetForegroundWindow(hwnd)
            time.sleep(0.12)
        return is_game_foreground(ctx)
    except Exception:
        return False


def pin_game_on_top(ctx: Any, on: bool) -> bool:
    """对局期间把游戏窗口钉在最上层。

    为什么不是"只在前台就够了"：一条龙自己的 GUI 可以盖住游戏，而且它不属于
    `game_win`，任何按屏幕坐标的点击都会落到它上面（真机 20:14 就点进了一条龙的
    「确认」弹窗，触发 recovery dismiss_modal）。钉住游戏能同时解决三件事：
    点击落点正确、截图不被遮挡、用户仍能看到画面（一条龙退到后面）。
    """
    if not _WIN32_AVAILABLE:
        return False
    try:
        hwnd = ctx.controller.game_win.get_hwnd()
        if not hwnd:
            return False
        win32gui.SetWindowPos(
            hwnd,
            win32con.HWND_TOPMOST if on else win32con.HWND_NOTOPMOST,
            0, 0, 0, 0,
            win32con.SWP_NOMOVE | win32con.SWP_NOSIZE | win32con.SWP_NOACTIVATE,
        )
        return True
    except Exception:
        return False


def _pre_hover_target(ctx: Any, game_pos: Any, *, send_wm_move: bool = False,
                      settle_sec: float = 0.045) -> bool:
    """点击前把光标移进按钮并悬停约 3 帧，让 UGUI 先收到 PointerEnter 再按下。"""
    if not _WIN32_AVAILABLE:
        return False
    try:
        game_win = ctx.controller.game_win
        hwnd = game_win.get_hwnd()
        if not hwnd:
            return False
        scaled = game_win.get_scaled_game_pos(game_pos)
        if scaled is None:
            return False
        cx, cy = int(scaled.x), int(scaled.y)
        screen_x, screen_y = win32gui.ClientToScreen(hwnd, (cx, cy))
        win32api.SetCursorPos((screen_x, screen_y))
        if send_wm_move:
            lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
            win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        if settle_sec > 0:
            time.sleep(settle_sec)
        return True
    except Exception:
        return False


def _resolve_verified_client_pos(hwnd: int, game_pos: Any, scaled: Any,
                                 target_label: str = "") -> tuple[int, int, int, int] | None:
    """校验客户区尺寸与 DPI 换算是否一致，返回可信的 (cx, cy, client_w, client_h)。"""
    cx, cy = int(scaled.x), int(scaled.y)
    client_w, client_h = 0, 0
    try:
        rect = win32gui.GetClientRect(hwnd)
        if isinstance(rect, (tuple, list)) and len(rect) == 4:
            client_w = int(rect[2]) - int(rect[0])
            client_h = int(rect[3]) - int(rect[1])
    except Exception:
        client_w, client_h = 0, 0

    if client_w <= 0 or client_h <= 0:
        # 测试桩可能没有 GetClientRect：只在"明确越界"时才拦
        try:
            rect = win32gui.GetClientRect(hwnd)
            if isinstance(rect, (tuple, list)) and len(rect) == 4 and (
                int(rect[2]) - int(rect[0]) <= 0 or int(rect[3]) - int(rect[1]) <= 0
            ):
                log.warning(f"[auction_omni][CLICK] 客户区尺寸无效({client_w}x{client_h})，取消点击 target={target_label}")
                return None
        except Exception:
            pass
        return cx, cy, client_w, client_h

    exp_x = max(0, min(client_w - 1, int(round(float(game_pos.x) * client_w / 1920.0))))
    exp_y = max(0, min(client_h - 1, int(round(float(game_pos.y) * client_h / 1080.0))))
    tol_x = max(8, int(client_w * 0.02))
    tol_y = max(8, int(client_h * 0.02))
    if (
        cx < 0 or cx >= client_w or cy < 0 or cy >= client_h
        or abs(cx - exp_x) > tol_x or abs(cy - exp_y) > tol_y
    ):
        log.warning(
            f"[auction_omni][CLICK] DPI/客户区坐标校正 target={target_label or '-'} "
            f"scaled=({cx},{cy}) -> expected=({exp_x},{exp_y}) client=({client_w}x{client_h})"
        )
        cx, cy = exp_x, exp_y
    return cx, cy, client_w, client_h


def _post_virtual_click(ctx: Any, game_pos: Any, press_time: float = 0.20,
                        target_label: str = "") -> bool:
    """后台点击：不抢焦点，但按 Unity 的要求锚定光标 + 准确 lparam + 长按压。"""
    if not _WIN32_AVAILABLE:
        return False
    old_pos: tuple[int, int] | None = None
    try:
        game_win = ctx.controller.game_win
        hwnd = game_win.get_hwnd()
        if not hwnd:
            log.warning(f"[auction_omni][CLICK] 虚拟点击失败(无 hwnd) target={target_label}")
            return False
        scaled = game_win.get_scaled_game_pos(game_pos)
        if scaled is None:
            log.warning(f"[auction_omni][CLICK] 虚拟点击坐标越界 target={target_label} pos1080=({game_pos.x},{game_pos.y})")
            return False

        resolved = _resolve_verified_client_pos(hwnd, game_pos, scaled, target_label=target_label)
        if resolved is None:
            return False
        cx, cy, client_w, client_h = resolved
        lparam = ((cy & 0xFFFF) << 16) | (cx & 0xFFFF)
        screen_x, screen_y = win32gui.ClientToScreen(hwnd, (cx, cy))
        eff_press = max(0.20, float(press_time))

        old_pos = win32api.GetCursorPos()
        win32api.SetCursorPos((screen_x, screen_y))
        win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        time.sleep(0.045)

        win32gui.SendMessage(hwnd, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        time.sleep(0.02)
        # 防漂移 1：按下前重新锚定光标
        win32api.SetCursorPos((screen_x, screen_y))
        win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONDOWN, win32con.MK_LBUTTON, lparam)
        time.sleep(eff_press)
        # 防漂移 2：抬起前再锚定一次（200 ms 按压窗口里鼠标可能被挪走）
        win32api.SetCursorPos((screen_x, screen_y))
        win32gui.PostMessage(hwnd, win32con.WM_MOUSEMOVE, 0, lparam)
        win32gui.PostMessage(hwnd, win32con.WM_LBUTTONUP, 0, lparam)
        time.sleep(0.08)
        log.info(
            f"[auction_omni][CLICK] mode=BG_VIRTUAL target={target_label or '-'} "
            f"pos1080=({game_pos.x},{game_pos.y}) client=({cx},{cy}) "
            f"rect=({client_w}x{client_h}) press={eff_press:.2f}s"
        )
        return True
    except Exception:
        log.error(f"[auction_omni][CLICK] 虚拟点击异常 target={target_label}", exc_info=True)
        return False
    finally:
        if old_pos is not None:
            with contextlib.suppress(Exception):
                win32api.SetCursorPos(old_pos)


def _run_foreground_click(ctx: Any, game_pos: Any, *, press_time: float, od_bg: bool,
                          fg: bool, target_label: str) -> bool:
    """真实前台点击（45 ms 悬停 + 40 ms 抬起滞留），即使 od_bg=True 也强制走硬件点击。"""
    global LAST_CLICK_MODE
    LAST_CLICK_MODE = "OD_FG(bg_on)" if od_bg else "OD_FG"
    if od_bg:
        ensure_mouse = getattr(ctx.controller, "_ensure_mouse_mode", None)
        if callable(ensure_mouse):
            with contextlib.suppress(Exception):
                ensure_mouse()
    _pre_hover_target(ctx, game_pos, send_wm_move=False, settle_sec=0.045)
    fg_click = getattr(ctx.controller, "_foreground_click", None)
    if callable(fg_click):
        ok = bool(fg_click(game_pos, press_time=press_time))
    else:
        ok = bool(ctx.controller.click(game_pos, press_time=press_time))
    if ok:
        time.sleep(0.04)
    log.info(
        f"[auction_omni][CLICK] mode={'OD_FG(bg_on)' if od_bg else 'OD_FG'} "
        f"target={target_label or '-'} pos1080=({game_pos.x},{game_pos.y}) "
        f"fg={fg} press={press_time:.2f}s ok={ok}"
    )
    return ok


def smart_click_point(ctx: Any, game_pos: Any, *, prefer_bg_virtual: bool = False,
                      press_time: float = 0.20, target_label: str = "") -> bool:
    """前后台自适应点击：前台走真实点击，后台走带 lparam 的虚拟点击。"""
    global LAST_CLICK_MODE
    od_bg = bool(getattr(ctx.controller, "background_mode", False))
    fg = is_game_foreground(ctx)
    eff_press = max(0.18, float(press_time))

    if fg:
        return _run_foreground_click(ctx, game_pos, press_time=eff_press, od_bg=od_bg,
                                     fg=True, target_label=target_label)

    if od_bg or prefer_bg_virtual:
        if od_bg:
            ensure_mouse = getattr(ctx.controller, "_ensure_mouse_mode", None)
            if callable(ensure_mouse):
                with contextlib.suppress(Exception):
                    ensure_mouse()
        if _post_virtual_click(ctx, game_pos, press_time=eff_press, target_label=target_label):
            LAST_CLICK_MODE = "OD_BG_VIRTUAL"
            return True
        LAST_CLICK_MODE = "OD_BG_FALLBACK"
        fallback = bool(ctx.controller.click(game_pos, press_time=eff_press))
        log.info(
            f"[auction_omni][CLICK] mode=OD_BG_FALLBACK target={target_label or '-'} "
            f"pos1080=({game_pos.x},{game_pos.y}) ok={fallback}"
        )
        return fallback

    with contextlib.suppress(Exception):
        ctx.controller.active_window()
        time.sleep(0.08)
    fg = is_game_foreground(ctx)
    if not fg:
        log.warning(
            f"[auction_omni][CLICK] 窗口未能置前 target={target_label or '-'} "
            f"pos1080=({game_pos.x},{game_pos.y})"
        )
    LAST_CLICK_MODE = "OD_FG_ACTIVATED"
    return _run_foreground_click(ctx, game_pos, press_time=eff_press, od_bg=False,
                                 fg=fg, target_label=target_label)


def _post_virtual_key(ctx: Any, key_name: str, press_time: float = 0.08) -> bool:
    """向后台窗口投递按键消息（不抢焦点）。"""
    if not _WIN32_AVAILABLE:
        return False
    vk = _VK_MAP.get(str(key_name).lower())
    if vk is None:
        return False
    try:
        hwnd = ctx.controller.game_win.get_hwnd()
        if not hwnd:
            return False
        win32gui.SendMessage(hwnd, win32con.WM_ACTIVATE, win32con.WA_ACTIVE, 0)
        time.sleep(0.02)
        win32gui.PostMessage(hwnd, win32con.WM_KEYDOWN, vk, 0)
        time.sleep(max(0.05, press_time))
        win32gui.PostMessage(hwnd, win32con.WM_KEYUP, vk, 0)
        log.info(f"[auction_omni][KEY] mode=BG_VIRTUAL key={key_name}")
        return True
    except Exception:
        log.error(f"[auction_omni][KEY] 后台虚拟按键 {key_name} 失败", exc_info=True)
        return False


def smart_tap_key(ctx: Any, key_name: str, *, prefer_bg_virtual: bool = False,
                  press_time: float = 0.08) -> bool:
    """前后台自适应按键：虚拟手柄 → 后台消息 → 键盘控制器 → 前台 btn_press。"""
    od_bg = bool(getattr(ctx.controller, "background_mode", False))
    fg = is_game_foreground(ctx)
    key_lower = str(key_name).lower()
    eff_press = max(0.05, float(press_time))

    if od_bg:
        action = OD_BG_GAMEPAD_ACTION_MAP.get(key_lower)
        action_keys = getattr(ctx.controller, "gamepad_action_keys", None) or {}
        if action and action in action_keys:
            with contextlib.suppress(Exception):
                ok = bool(ctx.controller.click(gamepad_key=action))
                log.info(f"[auction_omni][KEY] mode=OD_BG_GAMEPAD key={key_name} action={action} ok={ok}")
                if ok:
                    return True
        if _post_virtual_key(ctx, key_name, press_time=eff_press):
            return True
        kb = getattr(ctx.controller, "keyboard_controller", None)
        if kb is not None:
            with contextlib.suppress(Exception):
                kb.tap(key_name)
                log.info(f"[auction_omni][KEY] mode=OD_BG_KB key={key_name}")
                return True
        return False

    if not fg:
        if prefer_bg_virtual and _post_virtual_key(ctx, key_name, press_time=eff_press):
            return True
        fg = force_game_foreground(ctx)
        if not fg:
            with contextlib.suppress(Exception):
                ctx.controller.active_window()
                time.sleep(0.12)
        log.info(f"[auction_omni][KEY] focus_before_press foreground={fg}")

    btn_press = getattr(ctx.controller, "btn_press", None)
    if callable(btn_press):
        try:
            btn_press(key_name, press_time=eff_press)
            log.info(f"[auction_omni][KEY] mode=OD_FG key={key_name} press={eff_press:.2f}s")
            return True
        except KeyError:
            pass
        except Exception:
            log.warning(f"[auction_omni][KEY] btn_press({key_name}) 失败", exc_info=True)
    kb = getattr(ctx.controller, "keyboard_controller", None)
    if kb is not None:
        with contextlib.suppress(Exception):
            kb.tap(key_name)
            log.info(f"[auction_omni][KEY] mode=OD_FG_KB key={key_name}")
            return True
    return _post_virtual_key(ctx, key_name, press_time=eff_press)
