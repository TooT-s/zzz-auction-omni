"""拍卖一条龙的设置弹窗（OneDragon 应用设置 · FLYOUT 模式）。

被发现的方式是文件名约定：插件目录根下 ``*_app_setting.py``，且模块里**只有一个**
``AppSettingProvider`` 子类（见 ``one_dragon_qt.services.app_setting.app_setting_manager``）。
所以本文件不要 import 别的 provider 实现，也不要再定义一个子类。

设计取舍：
* 只放**能一眼说清后果**的开关与数值；``engine_command`` 这种自由文本才用输入框。
* 风险项默认值一律取「不动手」：``dry_run`` 默认开、``auto_recovery``/``timing_gate``/
  ``guardrail``/``common_value_shrinkage`` 默认关。页面不改语义，只改取值。
* 读写走 ``YamlConfigAdapter``：它取 ``getattr(config, field)``，也就是走
  :class:`~auction_omni.config.AuctionOmniConfig` 的 property，所以这里不需要
  也不应该复制一份默认值与夹取逻辑。
"""
import sys as _sys
from pathlib import Path as _Path

# 管理器用 resolve_module_name(setting_file, source, base_dir) 算 dotted 名：
# DEV/THIRD_PARTY 时 module_root 可能是 plugins/.dev（而不是插件目录），此时
# * 模块名里带连字符（``zzz-auction-omni.auction_omni_app_setting``），且
# * 插件目录**没有**进 sys.path，``import auction_omni`` 会 ModuleNotFoundError。
# 这里按自身文件位置兜底，让本文件在两种 base_dir 下都能导入。
_PLUGIN_ROOT = str(_Path(__file__).resolve().parent)
if _PLUGIN_ROOT not in _sys.path:
    _sys.path.insert(0, _PLUGIN_ROOT)

from one_dragon.base.config.config_item import ConfigItem
from one_dragon_qt.services.app_setting.app_setting_provider import AppSettingProvider, SettingType
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QScrollArea, QVBoxLayout, QWidget

from one_dragon_qt.widgets.app_setting.app_setting_flyout import AppSettingFlyout
from one_dragon_qt.widgets.setting_card.combo_box_setting_card import ComboBoxSettingCard
from one_dragon_qt.widgets.setting_card.spin_box_setting_card import (
    DoubleSpinBoxSettingCard,
    SpinBoxSettingCard,
)
from one_dragon_qt.widgets.setting_card.switch_setting_card import SwitchSettingCard
from one_dragon_qt.widgets.setting_card.text_setting_card import TextSettingCard
from one_dragon_qt.widgets.setting_card.yaml_config_adapter import YamlConfigAdapter

from auction_omni.config import (
    AgentEnum,
    ArenaEnum,
    RiskEnum,
    StrategyEnum,
)
from auction_omni.const import APP_ID

FINAL_STYLE_OPTIONS = [
    ConfigItem("阶梯加价（默认）", "gradual"),
    ConfigItem("保险一口（最低可赢价）", "insurance"),
    ConfigItem("覆盖一口（直接到顶）", "cover"),
]

#: 默认值照抄 ``AuctionOmniConfig`` 的 get 默认参数，仅用于"属性读不到时"的兜底展示。
_SWITCHES = [
    # key, 标题, 说明, 默认值
    ("dry_run", "演练模式（不点击）", "只截图与决策，不写游戏状态。首次接入必须开着跑一轮", True),
    ("auto_match", "自动匹配（选角色→选场次→匹配）",
     "在大厅自动点头像切到配置角色、点场次、点匹配。角色只在匹配前切换；"
     "匹配会花门票，确认 lobby_step 日志判定正确后再开", False),
    ("auto_enter_room", "自动进房", "余额与门槛都够时自己进房间；关掉就停在房间外", False),
    ("auto_recovery", "异常自动恢复", "卡住/弹窗时按恢复动作点击。坐标未标定时乱点比不点更糟", False),
    ("frame_gate_enabled", "画面未变不重复决策", "省 OCR 与 CPU；关掉会每轮都重新识别", True),
    ("timing_gate", "按倒计时出手", "读得到倒计时就压到最后一刻；读不到照旧立即出手", False),
    ("verification_required", "操作后必须校验", "每次点击后确认识别结果再继续，慢但稳", True),
    ("arbitrate_final", "终拍双源仲裁", "插件独立算一版出价，与引擎取小", True),
    ("use_price_model", "记录盒值分布", "终拍前跑一次分布，把胜率写进日志（不否决）", True),
    ("bid_optimizer", "期望收益最优价", "在合法阶梯上最大化 胜率×(估值−出价)，只降不升", True),
    ("guardrail", "资金护栏", "按余额比例硬性止损，触发就本局停手", False),
    ("use_engine", "外部决策引擎", "接一个独立进程当后端；关掉就用进程内算法", False),
    ("bridge_enabled", "对外桥（供外部程序调用）", "暴露 /api/bridge/*，放开 127.0.0.1 端口", True),
    ("dashboard_enabled", "结果面板", "本地面板看行情、成交与日志", True),
]

_NUMBERS = [
    # key, 标题, 说明, 最小, 最大, 步长, 默认为 0 时的特殊文本
    ("target_matches", "循环局数", "0 表示无限挂机（手动停止）", 0, 200, 1, "无限"),
    ("max_final_bid_cap", "终拍硬顶", "0 表示不设，跟随估值与余额", 0, 100_000_000, 500_000, "不设"),
    ("max_total_loss", "累计亏损上限", "0 表示不设；跨局累计，触顶就停", 0, 100_000_000, 500_000, "不设"),
    ("min_profit", "预留利润", "出价必须比估值低这么多才算机会", 0, 10_000_000, 100_000, "不设"),
    ("min_room_margin", "进房安全边距", "余额要高于门槛这么多才进房", 0, 10_000_000, 50_000, "不设"),
    ("room_unit_value", "进房单位价", "估算进房门槛用的单价", 10_000, 1_000_000, 10_000, None),
    ("bid_optimizer_min_profit", "最优价的收益门槛", "期望收益低于它就不出这一手", 0, 10_000_000, 100_000, "不设"),
    ("bridge_port", "对外桥端口", "只监听 127.0.0.1", 1024, 65535, 1, None),
    ("dashboard_port", "结果面板端口", "只监听 127.0.0.1", 1024, 65535, 1, None),
]

_DOUBLES = [
    # key, 标题, 说明, 最小, 最大, 步长
    ("min_win_prob", "胜率否决线", "P(盒值≥出价) 低于它就不出价；0 表示不否决", 0.0, 1.0, 0.05),
    ("common_value_shrinkage", "共同价值收缩 k", "E[V|赢] ≈ 均值 − k·σ；0 表示关闭（待标定）", 0.0, 2.0, 0.05),
    ("max_loss_ratio", "单局亏损比例上限", "资金护栏用的比例，0.05 即余额的 5%", 0.0, 1.0, 0.01),
    ("premium_weight", "溢价权重", "把溢价并入估值时的权重", 0.0, 1.0, 0.05),
]


class AuctionOmniSettingsFlyout(AppSettingFlyout):
    """按"怎么玩 → 怎么算 → 怎么连"分组，别把 30 张卡平铺成一堵墙。"""

    def _setup_ui(self, layout):
        # 32 张卡直接摊进 flyout 的 QVBoxLayout 会把它撑成一条长龙——用户实测的表现是
        # "一长串的参数，没有滑动面板"。千王之王（同为拍卖域）的做法是外面套一层
        # 固定尺寸的 QScrollArea：弹窗大小不变，卡片在容器里滚。
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFixedWidth(640)
        scroll.setMaximumHeight(560)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget(scroll)
        container.setStyleSheet("background: transparent;")
        inner_layout = QVBoxLayout(container)
        inner_layout.setContentsMargins(0, 0, 12, 0)
        inner_layout.setSpacing(6)
        scroll.setWidget(container)
        layout.addWidget(scroll)
        layout = inner_layout

        self.cards: dict[str, object] = {}

        def add(card):
            layout.addWidget(card)

        arena = ComboBoxSettingCard(
            icon='', title='目标场次', content='场次决定门票与箱值量级',
            options_enum=ArenaEnum, margins=self.card_margins,
        )
        self.cards['arena'] = arena
        add(arena)

        for card_list, key, title, content in (
            (StrategyEnum, 'strategy', '策略', '智能闭环按后验挑动作；其余是单点策略'),
            (RiskEnum, 'risk_profile', '风险档位', '目标胜率档，影响出价激进度'),
            (AgentEnum, 'agent', '代理人', '只影响线索与揭示模型'),
        ):
            combo = ComboBoxSettingCard(
                icon='', title=title, content=content,
                options_enum=card_list, margins=self.card_margins,
            )
            add(combo)
            self.cards[key] = combo

        for key, title, content, default in _SWITCHES:
            card = SwitchSettingCard(icon='', title=title, content=content,
                                     margins=self.card_margins)
            self.cards[key] = card
            add(card)

        for key, title, content, minimum, maximum, step, special in _NUMBERS:
            card = SpinBoxSettingCard(icon='', title=title, content=content,
                                      minimum=minimum, maximum=maximum, step=step,
                                      margins=self.card_margins)
            if special:
                card.spin_box.setSpecialValueText(special)
            self.cards[key] = card
            add(card)

        for key, title, content, minimum, maximum, step in _DOUBLES:
            card = DoubleSpinBoxSettingCard(icon='', title=title, content=content,
                                            minimum=minimum, maximum=maximum, step=step,
                                            margins=self.card_margins)
            self.cards[key] = card
            add(card)

        style = ComboBoxSettingCard(
            icon='', title='终拍风格', content='阶梯最省，覆盖最快',
            options_list=list(FINAL_STYLE_OPTIONS), margins=self.card_margins,
        )
        self.cards['final_style'] = style
        add(style)

        command = TextSettingCard(
            icon='', title='外部引擎命令',
            content='例如 python engine.py --serve；只在"外部决策引擎"打开时使用',
            input_placeholder='python -m my_engine --serve',
            margins=self.card_margins,
        )
        self.cards['engine_command'] = command
        add(command)

    def init_config(self):
        config = self.ctx.run_context.get_config(
            APP_ID, self.ctx.current_instance_idx, self.group_id
        )
        # 用 ConfigItem 的 label 与真实值的对应关系，避免再抄一遍枚举
        defaults = {
            'arena': ArenaEnum.UPSTART.value.value,
            'strategy': StrategyEnum.SMART.value.value,
            'risk_profile': RiskEnum.BALANCED.value.value,
            'agent': AgentEnum.YESHUNGUANG.value.value,
            'final_style': 'gradual',
            'engine_command': '',
        }
        for key, card in self.cards.items():
            if key == 'engine_command':
                card.init_with_adapter(
                    YamlConfigAdapter(config, key, default_val=defaults.get(key, ''))
                )
                continue
            card.init_with_adapter(
                YamlConfigAdapter(config, key, default_val=defaults.get(key, False))
            )


class AuctionOmniAppSetting(AppSettingProvider):
    app_id = APP_ID
    setting_type = SettingType.FLYOUT

    @staticmethod
    def get_setting_cls():
        return AuctionOmniSettingsFlyout
