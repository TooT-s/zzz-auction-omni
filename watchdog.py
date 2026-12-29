"""异常巡检：把「画面不是预期」分类成可执行动作，并给出降级等级。

原则（案例法第 3/7 条）：分不清状态时不允许「猜一个动作」，只能等待或停手；
连续异常必须升级到人类介入，而不是无限重试。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, Optional


class Recovery(str, Enum):
    CONTINUE = "continue"        # 正常，交给阶段分发
    WAIT = "wait"                # 画面未就绪：等待，不计数
    DISMISS = "dismiss"          # 可安全关闭的弹窗
    BACK_TO_LOBBY = "lobby"      # 返回大厅重来
    REENTER = "reenter"          # 重新进入房间
    STOP = "stop"                # 停手，需要人看


ROOM_ERROR_PATTERNS = (r"房间.*(异常|失效|不存在|已关闭)", r"房间已解散", r"无法进入")
KICK_PATTERNS = (r"连接.*(中断|失败|超时)", r"掉线", r"请重新登录", r"网络异常")


def _any(patterns: Iterable[str], text: str) -> bool:
    return any(re.search(pattern, text) for pattern in patterns)


@dataclass
class WatchdogVerdict:
    recovery: Recovery
    reason: str
    detail: str = ""


# 余额读不到时**依然要硬阻塞**的阶段：这些阶段一旦出手就是花掉本局的钱。
# 真机教训（2026-12-29）：旧版对所有阶段一律阻塞，结果大厅顶部余额 OCR 一失败，
# 整条指令就卡在「等待 / 余额不可读」，连「选场次、点匹配」都不做。
# 拆成两组（真机 2026-12-29 15:42 复盘）：出价必须知道余额，买线索不必。
# 旧版把 CLUE_BUY 也当成"无余额就停"，于是余额一读不到，线索阶段整段空转——
# 证据：20,700 条 lobby_strategy 对 62 条 clue_none，绝大多数线索帧死在那一行。
BID_PHASES = frozenset({"FINAL_BID", "CLUE_AUCTION"})
BUY_PHASES = frozenset({"CLUE_BUY", "PUBLIC_CLUE"})
SPENDING_PHASES = BID_PHASES | BUY_PHASES      # 兼容旧引用


def classify(phase: Optional[str], ocr_texts: Iterable[str] = (), *, unknown_streak: int = 0,
             black_screen: bool = False, balance_missing: bool = False,
             blocks_buy: bool = False) -> WatchdogVerdict:
    """把当前画面状况映射到唯一一个恢复动作。"""
    text = " ".join(str(t) for t in ocr_texts if t)
    if black_screen:
        return WatchdogVerdict(Recovery.WAIT, "黑屏/过场", "等待画面恢复")
    if _any(KICK_PATTERNS, text):
        return WatchdogVerdict(Recovery.STOP, "疑似掉线", text[:80])
    if _any(ROOM_ERROR_PATTERNS, text):
        return WatchdogVerdict(Recovery.BACK_TO_LOBBY, "房间异常", text[:80])
    if not phase or phase == "UNKNOWN":
        if unknown_streak >= 12:
            return WatchdogVerdict(Recovery.BACK_TO_LOBBY, "长时间无法识别画面", f"streak={unknown_streak}")
        return WatchdogVerdict(Recovery.WAIT, "画面识别中", f"streak={unknown_streak}")
    if balance_missing and phase in BID_PHASES:
        return WatchdogVerdict(Recovery.WAIT, "余额不可读", "禁止在无余额时出价")
    if balance_missing and phase in BUY_PHASES:
        # 买线索是**小额、单向、封顶**的（clue_max_price + 本局累计花费），
        # 默认不再被"余额读不到"冻住：真机 62 条 clue_none 就死在这一行。
        # 想要恢复旧口径（读不到余额就一毛不花）把 config.balance_backoff_blocks_buy 打开。
        if not blocks_buy:
            return WatchdogVerdict(Recovery.CONTINUE, "余额不可读（只允许买线索）", phase)
        return WatchdogVerdict(Recovery.WAIT, "余额不可读", "balance_backoff_blocks_buy=True")
    if balance_missing:
        # 大厅/选人/进场：没有"正在进行的出价"，读不到余额不该把状态机停住。
        return WatchdogVerdict(Recovery.CONTINUE, "余额不可读（本阶段不花钱）", phase)
    return WatchdogVerdict(Recovery.CONTINUE, "ok")


@dataclass
class StreakGuard:
    """连续失败/未知计数；超过阈值即停手，避免无限重试把局面弄坏。"""

    max_consecutive: int = 5
    unknown: int = 0
    failures: int = 0
    halted: bool = False
    halt_reason: str = ""
    history: list[str] = field(default_factory=list)

    def note_unknown(self) -> None:
        self.unknown += 1

    def note_success(self) -> None:
        self.unknown = 0
        self.failures = 0

    def note_failure(self, reason: str) -> None:
        self.failures += 1
        self.history.append(reason)
        del self.history[:-16]
        if self.failures >= self.max_consecutive:
            self.halt(f"连续失败 {self.failures} 次：{reason}")

    def halt(self, reason: str) -> None:
        self.halted = True
        self.halt_reason = reason

    def resume(self) -> None:
        self.halted = False
        self.halt_reason = ""
        self.unknown = 0

    def summary(self) -> dict[str, object]:
        return {
            "halted": self.halted,
            "halt_reason": self.halt_reason,
            "unknown": self.unknown,
            "failures": self.failures,
            "history": list(self.history),
        }
