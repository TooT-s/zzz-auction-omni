"""Final-auction decision engine.

Modes
-----
smart            posterior quantile risk ceiling + EV floor + dynamic timing
public_snipe     Dazhong follow-up until threshold, capped by ref_min floor
pure_dividend    never bid (farm dividends / round rewards)
floor_arbitrage  only bid when displayed ref_min covers entry + spent (zero-clue)
pressure         Fuhao Nicole pressure mode, hard 3.1M ceiling

Risk mapping (single number, no double clamp):
    conservative -> P(V >= bid+sunk) >= 75%  -> cap = Q25 - sunk - min_profit
    balanced     -> 65%                      -> cap = Q35 - sunk - min_profit
    aggressive   -> 55%                      -> cap = Q45 - sunk - min_profit
with EV cap = mean - sunk - min_profit, balance / user hard cap and market
competition penalty applied afterwards.  recommended_cap (0.88*P50) is display only.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .config import OmniConfig
from .models import VENUES, FinalTicket, Posterior


@dataclass
class FinalContext:
    round_num: int = 1
    current_highest: Optional[int] = None
    next_legal_bid: Optional[int] = None
    remaining_bids: Optional[int] = None
    seconds_left: Optional[int] = None
    balance: Optional[int] = None
    spent: int = 0
    leading: bool = False
    ref_min: Optional[int] = None
    ref_max: Optional[int] = None
    competition_pressure: float = 0.0
    user_hard_cap: int = 0
    now: float = 0.0


def _clamp01(x: float) -> float:
    return 0.0 if x < 0 else 1.0 if x > 1 else x


class DecisionEngine:
    # ------------------------------------------------------------------ final bid
    def decide_final(
        self,
        cfg: OmniConfig,
        posterior: Optional[Posterior],
        ctx: FinalContext,
        *,
        busy: bool = False,
        stale: bool = False,
        provisional: bool = False,
    ) -> FinalTicket:
        rules = VENUES[cfg.venue]
        hard = int(ctx.user_hard_cap or cfg.max_final_bid_cap or 0)
        next_legal = ctx.next_legal_bid if ctx.next_legal_bid is not None else rules.next_legal_bid(ctx.current_highest)
        base: dict[str, Any] = dict(
            arena=cfg.venue, risk_profile=cfg.risk, current_highest=ctx.current_highest,
            next_legal_bid=next_legal, user_hard_cap=hard, mode=cfg.strategy,
            busy=busy, stale=stale, provisional=provisional,
            confidence=posterior.confidence if posterior is not None else "low",
            ready=not busy, committed=not busy and not stale,
        )

        def finish(action: str, walk: Optional[int], target: Optional[int], reason: str,
                   recommended: int = 0, win_prob: Optional[float] = None,
                   ev: Optional[float] = None) -> FinalTicket:
            eff: Optional[int]
            if walk is None:
                eff = None
            elif walk == 0:
                eff = 0
            else:
                eff = walk if hard <= 0 else min(walk, hard)
            # defensive: never emit an illegal target
            if target is not None and (eff is None or target > eff or not rules.is_legal_bid(target)):
                target = None
                if action == "bid":
                    action = "stop"
                    reason += "（引擎自检：目标非法已停手）"
            walk_out = None if walk is None else int(walk)
            return FinalTicket(
                action=action, walk_away_bid=walk_out, effective_walk_away_bid=eff,
                recommended_cap=int(recommended or 0), target_bid=target,
                win_prob=win_prob, ev=ev, reason=reason, **base,
            )

        # 0. stale / busy / provisional -> never trade, never revive a ceiling
        if busy or stale or provisional:
            why = "busy" if busy else "stale" if stale else "provisional"
            return finish("hold", None, None, f"决策状态 {why}：禁止新交易（不复活上限）")

        # 1. pure dividend: never bid
        if cfg.strategy == "pure_dividend":
            return finish("stop", 0, None, "纯挂机模式：不出价，坐等结算分红", win_prob=None, ev=0.0)

        # 2. mode ceilings that do not need a posterior
        if cfg.strategy in ("public_snipe", "floor_arbitrage", "pressure"):
            return self._decide_mode_ceiling(cfg, rules, ctx, next_legal, hard, finish)

        # 3. smart mode
        if posterior is None:
            return finish("hold", None, None, "估值不可用（引擎超时/未就绪）：只等待，不追价")
        if posterior.confidence == "low" or posterior.valid_sims < 30:
            return finish("hold", None, None, "估值置信度过低（有效样本不足）：暂停出价")

        w = cfg.target_win_prob
        q_cap = posterior.quantile(1.0 - w)           # strict break-even quantile for win prob
        sunk = int(ctx.spent) + rules.entry_fee
        min_profit = int(cfg.min_profit)
        cap_profit = q_cap - sunk - min_profit
        cap_ev = posterior.mean - sunk - min_profit
        cap_raw = min(cap_profit, cap_ev)
        pressure = _clamp01(float(ctx.competition_pressure or 0.0))
        cap_raw *= (1.0 - float(cfg.competition_cap_penalty) * pressure)
        if ctx.balance is not None:
            cap_raw = min(cap_raw, float(ctx.balance))
        if hard > 0:
            cap_raw = min(cap_raw, float(hard))

        walk = rules.legal_floor(min(cap_raw, float(rules.max_bid))) if cap_raw > 0 else 0
        # display-only baseline: Articulus h1 = 0.88 * P50 converted to bid price
        rec_raw = 0.88 * posterior.quantiles.get("P50", posterior.mean) - sunk
        recommended = rules.legal_floor(rec_raw) if rec_raw > 0 else 0

        basis = (
            f"[{cfg.risk}] 目标胜率 {w:.0%} → P{int(round((1 - w) * 100))}={q_cap:,.0f}；"
            f"EV上限 {cap_ev:,.0f}；竞争压力 {pressure:.2f}×{1 - cfg.competition_cap_penalty * pressure:.2f}"
        )

        if walk <= 0:
            return finish("stop", 0, None, f"上限为 0（{basis}），停手吃分红", recommended=recommended)
        if next_legal is None:
            return finish("stop", walk, None, f"无法计算下一合法报价（{basis}）", recommended=recommended)
        if next_legal > walk:
            return finish(
                "stop", walk, None,
                f"下一口 {next_legal:,} > 上限 {walk:,}，停手（{basis}）", recommended=recommended,
            )
        if ctx.remaining_bids is not None and ctx.remaining_bids <= 0:
            return finish("stop", walk, None, "终拍出价次数已用完，停手", recommended=recommended)
        if ctx.leading:
            return finish("hold", walk, None, f"当前已领先，等待对手（上限 {walk:,}）", recommended=recommended,
                          win_prob=posterior.break_even_prob(next_legal, ctx.spent, rules.entry_fee))

        secs = ctx.seconds_left
        rem = ctx.remaining_bids
        eff_cap = walk
        # last-second single-attempt guard (LLsetnow late_guard_ratio)
        if secs is not None and secs <= 3 and rem == 1 and cfg.late_guard_ratio < 0.999:
            guarded = rules.legal_floor(walk * cfg.late_guard_ratio)
            if guarded < next_legal:
                return finish("stop", walk, None,
                              f"末秒仅剩 1 次：{next_legal:,} 超过防守上限 {walk * cfg.late_guard_ratio:,.0f}，防踩坑放弃",
                              recommended=recommended)
            eff_cap = guarded

        # wait for the last seconds
        if secs is not None and secs > cfg.start_bid_sec:
            if cfg.bait_enabled and posterior.mean > 0 and rem is not None and rem >= cfg.bait_min_remaining_bids:
                ratio = (ctx.current_highest or 0) / max(posterior.mean, 1.0)
                bait_limit = rules.legal_floor(walk * cfg.bait_max_ratio)
                if secs <= 10 and ratio >= cfg.bait_aggression_ratio and bait_limit >= next_legal:
                    wp = posterior.break_even_prob(next_legal, ctx.spent, rules.entry_fee)
                    return finish("bid", walk, next_legal,
                                  f"RL动态博弈·诱敌抬价 +{next_legal:,}（{basis}）",
                                  recommended=recommended, win_prob=wp,
                                  ev=posterior.expected_net(next_legal, ctx.spent, rules.entry_fee))
            return finish(
                "hold", walk, None,
                f"等待最后 {cfg.start_bid_sec} 秒再出价（当前剩 {secs} 秒，上限 {walk:,}，{basis}）",
                recommended=recommended, win_prob=posterior.break_even_prob(next_legal, ctx.spent, rules.entry_fee),
            )

        target = next_legal
        tag = "稳步跟价"
        if rem is not None and rem <= 2 and (eff_cap - next_legal) >= 3 * rules.bid_step:
            jump = max(2, int(cfg.snipe_jump_steps))
            target = min(eff_cap, next_legal + jump * rules.bid_step)
            tag = f"保次数跳价 +{jump} 步"
        elif secs is not None and secs <= cfg.snipe_sec and eff_cap > 0:
            margin = (eff_cap - next_legal) / eff_cap
            if margin >= cfg.snipe_margin_ratio:
                if cfg.snipe_jump_steps >= 4:
                    target = eff_cap
                    tag = "终盘封顶"
                else:
                    target = min(eff_cap, next_legal + int(cfg.snipe_jump_steps) * rules.bid_step)
                    tag = f"终盘跳价 +{int(cfg.snipe_jump_steps)} 步"
        target = min(target, eff_cap)  # never exceed effective (guarded) ceiling
        wp = posterior.break_even_prob(target, ctx.spent, rules.entry_fee)
        ev = posterior.expected_net(target, ctx.spent, rules.entry_fee)
        return finish(
            "bid", walk, target,
            f"RL动态博弈·{tag}：出 {target:,}（next={next_legal:,}，上限 {walk:,}，回本率 {wp:.0%}，{basis}）",
            recommended=recommended, win_prob=wp, ev=ev,
        )

    # ------------------------------------------------------------------ non-smart modes
    def _decide_mode_ceiling(self, cfg, rules, ctx, next_legal, hard, finish) -> FinalTicket:
        secs = ctx.seconds_left
        rem = ctx.remaining_bids
        if cfg.strategy == "public_snipe":
            cap = int(cfg.public_bid_cap)
            if cfg.floor_boost_ref_min and ctx.ref_min:
                cap = max(cap, int(ctx.ref_min))
            reason_prefix = f"大众场跟拍收手：阈值 {cap:,}"
        elif cfg.strategy == "floor_arbitrage":
            if not ctx.ref_min or ctx.ref_min <= 0:
                return finish("stop", 0, None, "保底捡漏：无公共最低价 ref_min，放弃")
            cap = int(ctx.ref_min) - int(ctx.spent) - rules.entry_fee
            reason_prefix = f"保底捡漏：ref_min {ctx.ref_min:,} − 支出 {ctx.spent:,} − 入场费 {rules.entry_fee:,}"
            if cap < rules.opening_bid:
                return finish("stop", 0, None, f"{reason_prefix} → 上限 {cap:,} 低于起拍价，放弃")
        else:  # pressure
            cap = int(cfg.pressure_cap)
            reason_prefix = f"富豪场压分：硬上限 {cap:,}"
        if hard > 0:
            cap = min(cap, int(hard))
        if ctx.balance is not None:
            cap = min(cap, int(ctx.balance))
        walk = rules.legal_floor(cap) if cap > 0 else 0
        if walk <= 0:
            return finish("stop", 0, None, f"{reason_prefix}；无正上限，停手")
        if next_legal is None:
            return finish("stop", walk, None, f"{reason_prefix}；无法计算下一口")
        if next_legal > walk:
            return finish("stop", walk, None, f"{reason_prefix}；下一口 {next_legal:,} > 上限 {walk:,}，停手")
        if rem is not None and rem <= 0:
            return finish("stop", walk, None, f"{reason_prefix}；出价次数已用完")
        if ctx.leading:
            return finish("hold", walk, None, f"{reason_prefix}；已领先，等待")
        if secs is not None and secs > cfg.start_bid_sec:
            return finish("hold", walk, None, f"{reason_prefix}；等待最后 {cfg.start_bid_sec} 秒")
        return finish("bid", walk, next_legal, f"{reason_prefix}；跟到 {next_legal:,}")

    # ------------------------------------------------------------------ early rush (opt-in)
    def early_rush_allowed(self, cfg: OmniConfig, posterior: Optional[Posterior], ctx: FinalContext,
                           early_fee: int) -> tuple[bool, str]:
        if not cfg.enable_early_rush:
            return False, "早拍默认关闭（防高额抢拍费亏损）"
        if ctx.round_num < 2:
            return False, "第 1 回合不抢拍"
        if posterior is None or posterior.confidence == "low":
            return False, "估值置信度不足，不抢拍"
        rules = VENUES[cfg.venue]
        conservative_gain = posterior.low_bound - early_fee - int(ctx.spent) - rules.entry_fee
        if conservative_gain <= int(cfg.min_profit):
            return False, f"保守下界优势 {conservative_gain:,} 未覆盖抢拍费与利润要求"
        return True, f"保守下界优势 {conservative_gain:,} 覆盖抢拍费 {early_fee:,}"
