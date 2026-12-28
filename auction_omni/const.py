"""插件常量：应用标识、场次规则、终拍 ROI 与节点文案。

场次数值来自实机录像校准（与 auction_afk 1.1.3 常量一致），坐标基准 1920x1080。
"""
from __future__ import annotations

APP_ID = "auction_omni"
APP_NAME = "拍卖大亨 · 全能一条龙"
DEFAULT_GROUP = False
NEED_NOTIFY = True

VERSION = "0.2.0"
CONTRACT_VERSION = "1.1.0"
ALGO_EPOCH = 110
# 与 auction_afk 的 client 默认地址 http://127.0.0.1:8765 对齐，开箱即用
BRIDGE_DEFAULT_PORT = 8765
MIN_PLUGIN_VERSION = "1.1.0"
DASHBOARD_DEFAULT_PORT = 8770

ARENA_ENTRY_FEES: dict[str, int] = {"public": 0, "upstart": 50_000, "tycoon": 100_000}
ARENA_BID_STEPS: dict[str, int] = {"public": 20_000, "upstart": 250_000, "tycoon": 500_000}
ARENA_MIN_START_BIDS: dict[str, int] = {"public": 30_000, "upstart": 250_000, "tycoon": 600_000}
ARENA_CLUE_AUCTION_STEPS: dict[str, int] = {"public": 1_000, "upstart": 2_000, "tycoon": 5_000}

ARENA_ALIASES: dict[str, str] = {
    "public": "public", "dazhong": "public", "大众场": "public",
    "upstart": "upstart", "xingui": "upstart", "新贵场": "upstart",
    "tycoon": "tycoon", "fuhao": "tycoon", "富豪场": "tycoon",
}

ARENA_DISPLAY_NAMES: dict[str, str] = {"public": "大众场", "upstart": "新贵场", "tycoon": "富豪场"}


def canonical_arena(arena_key: str | None) -> str:
    """把中文/拼音/英文场次键归一化为 public / upstart / tycoon。"""
    key = str(arena_key or "upstart").strip().lower()
    return ARENA_ALIASES.get(key, key if key in ARENA_BID_STEPS else "upstart")


def next_legal_bid(current_highest: int, arena_key: str) -> int:
    """当前最高价对应的下一合法最低出价档位。"""
    arena = canonical_arena(arena_key)
    step = ARENA_BID_STEPS[arena]
    cur = max(0, int(current_highest or 0))
    return cur + step if cur > 0 else ARENA_MIN_START_BIDS[arena]


def is_legal_bid(bid: int, arena_key: str, current_highest: int = 0) -> bool:
    """目标价是否落在当前最高价对应的离散出价网格上。"""
    origin = next_legal_bid(current_highest, arena_key)
    step = ARENA_BID_STEPS[canonical_arena(arena_key)]
    value = int(bid)
    return value >= origin and (value - origin) % step == 0


# 终拍定向 ROI（1920x1080 基准，按实际分辨率等比缩放）
ROI_COUNTDOWN = (910, 20, 1010, 100)
ROI_FINAL_TOP1_BID = (1440, 243, 1763, 348)
ROI_MY_PENDING_BID = (1290, 666, 1710, 726)
ROI_FINAL_ACTION_BAR = (1150, 847, 1823, 1047)
ROI_FINAL_LEADERBOARD = (1150, 215, 1835, 705)
ROOM_ERROR_MODAL_BTN = (480, 480, 1440, 880)

NODE_STATUS: dict[str, str] = {
    "LOBBY": "大厅 / 选场",
    "MATCHING": "匹配中",
    "PREPARING": "准备阶段",
    "CLUE_BUY": "线索购买",
    "CLUE_AUCTION": "线索抢拍",
    "FINAL_BID": "终局跟拍",
    "SETTLEMENT": "结算归档",
    "UNKNOWN": "画面识别中",
}
