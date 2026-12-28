"""代理人（角色）模型：只做三件事——认当前是谁、给出目标名、判断要不要切。

为什么要单独一层：

1. **只能先选后匹配**。真机上（用户 2026-12-29 反馈）角色在**进房之前**选定，
   匹配开始后不能换人。所以选人动作只允许发生在大厅（``LOBBY``）阶段，
   对局中任何"顺手点一下头像"的代码都是错的。
2. **不靠猜**。当前角色用大厅右侧的**技能徽章文案**认（叶瞬光=「品类揭示」，
   星见雅=「逐级揭示」），认不出/冲突一律返回 ``None``，由上层决定要不要切。
3. **默认叶瞬光**：配置默认值就是它，这里只提供词表与判据，不读配置。

纯函数，无点击、无 OCR 调用，可单测。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Optional

#: 配置里的默认角色（与 ``config.AgentEnum`` 的默认值同源）
DEFAULT_AGENT = "yeshunguang"


@dataclass(frozen=True)
class AgentSpec:
    key: str
    name: str
    #: 大厅右侧技能徽章会出现的文案；命中即认定"已装备该角色"
    badges: tuple[str, ...]
    #: 选人界面里可点的名字（第一个最准）
    click_names: tuple[str, ...]


AGENTS: dict[str, AgentSpec] = {
    "yeshunguang": AgentSpec(
        key="yeshunguang",
        name="叶瞬光",
        badges=("品类揭示", "叶瞬光"),
        click_names=("叶瞬光",),
    ),
    "miyabi": AgentSpec(
        key="miyabi",
        name="星见雅",
        badges=("逐级揭示", "星见雅"),
        click_names=("星见雅", "雅"),
    ),
    "general": AgentSpec(
        key="general",
        name="通用",
        badges=(),
        click_names=(),
    ),
}

#: 「雅」单字太容易撞（比如「优雅」「典雅」），所以只认这些组合
_AMBIGUOUS = {"雅": ("星见雅", "逐级揭示")}


def spec(agent: Optional[str]) -> AgentSpec:
    """按配置键取角色；未知键退回通用（不猜成叶瞬光，免得误切）。"""
    return AGENTS.get(str(agent or "").strip().lower(), AGENTS["general"])


def display_name(agent: Optional[str]) -> str:
    return spec(agent).name


def detect_equipped(texts: Iterable[str]) -> Optional[str]:
    """从大厅 OCR 文案里认出**已装备**的角色。

    判据：命中的徽章文案必须只指向一个角色；指向两个以上（例如同时看到
    「品类揭示」和「逐级揭示」）就返回 ``None``——那是读错了，不是"随便算一个"。
    """
    joined = " ".join(str(t).strip() for t in texts if str(t).strip())
    if not joined:
        return None
    hits: set[str] = set()
    for key, item in AGENTS.items():
        if not item.badges:
            continue
        for badge in item.badges:
            if badge in ("叶瞬光", "星见雅"):
                continue  # 名字本身不算徽章证据，避免和"选人界面的名字"混淆
            if badge in joined:
                hits.add(key)
    if len(hits) == 1:
        return next(iter(hits))
    # 「雅」单独出现时要求同屏有更明确的词
    for word, evidence in _AMBIGUOUS.items():
        if word in joined and any(k in joined for k in evidence):
            return "miyabi"
    return None


def needs_switch(equipped: Optional[str], target: Optional[str]) -> Optional[bool]:
    """要不要切角色。

    * ``equipped`` 认不出（``None``）→ 返回 ``None``：**不知道**，不是"要切"也不是"不用切"；
    * 目标是通用（不指定角色）→ ``False``；
    * 其余按 key 比较。
    """
    if equipped is None:
        return None
    target_spec = spec(target)
    if target_spec.key == "general":
        return False
    return equipped != target_spec.key


def click_names(agent: Optional[str]) -> tuple[str, ...]:
    return spec(agent).click_names


__all__ = [
    "AGENTS", "DEFAULT_AGENT", "AgentSpec", "spec", "display_name",
    "detect_equipped", "needs_switch", "click_names",
]
