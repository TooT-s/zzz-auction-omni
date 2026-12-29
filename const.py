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
# 场次的**价值下沿**（硬币），来源：真机大厅「推荐本金」三档（2026-12-29 15:42 截图）
#   大众场 300,000 / 新贵场 4,000,000 / 富豪场 8,000,000
# 它只用来回答"这局值不值得进"，**不许**当成"这一局盘面的下沿"去放大出价上限
# （零观测 + 场次统计下沿 = 拿别人的平均当自己的测量，见 docs/02 §风险）。
ARENA_VALUE_FLOOR: dict[str, int] = {"public": 300_000, "upstart": 4_000_000, "tycoon": 8_000_000}
ARENA_MIN_START_BIDS: dict[str, int] = {"public": 30_000, "upstart": 250_000, "tycoon": 600_000}
ARENA_CLUE_AUCTION_STEPS: dict[str, int] = {"public": 1_000, "upstart": 2_000, "tycoon": 5_000}

# 抢拍（第 2/3/4 回合）的手续费，按回合索引 0/1/2。
# 来源：sr420r/auction-tycoon-zzz README 的场次表（main@224d4059，2026-12-26）。
# 大众场没有拿到数字，故意留空——宁可让上层判"未确认"也不猜。
ARENA_SNIPE_FEES: dict[str, tuple[int, int, int]] = {
    "upstart": (150_000, 100_000, 50_000),
    "tycoon": (300_000, 200_000, 100_000),
}

ARENA_ALIASES: dict[str, str] = {
    # 长别名在前：detect_arena 是"包含即命中、先命中先用"，
    # 把「新贵场」放在「新贵」前可以避免短别名抢走结果。
    "public": "public", "dazhong": "public", "大众场": "public", "大众": "public",
    "upstart": "upstart", "xingui": "upstart", "新贵场": "upstart", "新贵": "upstart",
    "tycoon": "tycoon", "fuhao": "tycoon", "富豪场": "tycoon", "富豪": "tycoon",
    # 外部脚本/旧版用过的英文别名，必须归一化，否则会静默落到默认场次。
    "rich": "tycoon", "luxury": "tycoon", "nouveau": "upstart", "newmoney": "upstart",
}

ARENA_DISPLAY_NAMES: dict[str, str] = {"public": "大众场", "upstart": "新贵场", "tycoon": "富豪场"}


def canonical_arena(arena_key: str | None) -> str:
    """把中文/拼音/英文场次键归一化为 public / upstart / tycoon。"""
    key = str(arena_key or "upstart").strip().lower()
    return ARENA_ALIASES.get(key, key if key in ARENA_BID_STEPS else "upstart")


#: 引擎（``engine/config.py``）的场次词表是 dazhong / xingui / fuhao（LS-plan 契约），
#: 插件侧是 public / upstart / tycoon。翻译只做一次，就在这个出口。
ENGINE_VENUES: dict[str, str] = {"public": "dazhong", "upstart": "xingui", "tycoon": "fuhao"}


def to_engine_venue(arena_key: str | None) -> str:
    """插件场次键 → 引擎场次键（多处带别名都先各归各的）。"""
    return ENGINE_VENUES[canonical_arena(arena_key)]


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
# 恢复动作的点击目标：弹窗确认 / 遮罩中央 / 大厅返回
ROI_OVERLAY_CENTER = (760, 440, 1160, 640)
ROI_RETURN_LOBBY_BTN = (420, 880, 800, 990)

#: 导航点击之后等画面稳定的秒数。点击效果靠"前后帧指纹是否相同"判定，
#: 等太短会把慢加载误判成没反应，等太久又会拖慢导航本身。
CLICK_SETTLE_SEC = 0.8

# 盘面网格（1920x1080 基准，等比换算由 board.parse_board 完成）。
# 一次性揭示的方格阵在不同场次/版本里行列数会变，所以默认值可在 config 里覆盖：
# 宁可让用户校准，也不要把某一版本的布局写死。
BOARD_ROWS = 3
BOARD_COLS = 4
# 拍卖盘面是 12 列 × 10 行（富豪场）；BOARD_ROWS/BOARD_COLS 是"选 12 格"的界面格子，
# 两者不是一回事，别混用。
AUCTION_BOARD_ROWS = 10
AUCTION_BOARD_COLS = 12
AUCTION_BOARD_CELLS = AUCTION_BOARD_ROWS * AUCTION_BOARD_COLS
ROI_BOARD = (620, 300, 1300, 700)

# 大厅（选场/选房）
ROI_LOBBY_ARENA_TITLE = (600, 120, 1320, 220)
ROI_LOBBY_ROOM_LIST = (280, 260, 1640, 900)
ROI_LOBBY_ENTER_BTN = (760, 900, 1160, 990)
ROI_LOBBY_BALANCE = (1560, 20, 1900, 90)
#: 大厅右侧的代理人头像（点它进选人界面）。没有文字可 OCR，只能靠 ROI 兜底；
#: afk 的实现也是先点右侧头像再在选人界面点名字（见 upstream
#: ``auction_afk/app.py:2249-2300`` 的「选择代理人」节点）。
ROI_LOBBY_AVATAR = (1390, 800, 1570, 960)
#: 大厅右下角的「匹配」按钮。真机实测（2026-12-29 06:41）：按钮上的「匹配」两字
#: 全屏 OCR 读不到（字形被描边吃掉），只能按 ROI 点；位置取自 1924x1134 截图
#: 的 (1355..1635, 1015..1085) 归一化到 1080p。
ROI_LOBBY_MATCH_BTN = (1352, 967, 1632, 1034)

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
