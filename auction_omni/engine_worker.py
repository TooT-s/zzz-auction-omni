"""外部算子（引擎）的本地实现：从 stdin 读一行 JSON，往 stdout 写一行 JSON。

为什么要有它：一条龙插件的解释器是它自己的 venv，谁也不想为了一个估值模型去动
那里的依赖。把"重算 + 决策"放到**插件之外的一个进程**里，插件只负责截图、点按钮、
读状态，算不动就降级——这条分工也正好让换成 Rust 写的算子成为纯配置问题
（``engine_command`` 指到那个 exe 就行，协议不变）。

协议（每行一个 JSON 对象）：

    -> {"id": 1, "op": "advise", "payload": {...}}
    <- {"id": 1, "ok": true, "result": {...}}
    <- {"id": 1, "ok": false, "error": "unknown op"}

支持的 op：``ping`` / ``evaluate`` / ``advise`` / ``clue``。任何异常都变成 ``ok:false``，
绝不把栈打崩——上层看到 ``ok:false`` 就当"没有引擎"。
"""
from __future__ import annotations

import json
import sys
from typing import Any

from . import decision as decision_mod
from . import probability as probability_mod

ALGO_EPOCH = 1
SUPPORTED_OPS = ("ping", "evaluate", "advise", "clue")


def _reveals(raw: list[dict]) -> list[probability_mod.Reveal]:
    out = []
    for r in raw or []:
        out.append(probability_mod.Reveal(
            x=int(r.get("x", 0) or 0), y=int(r.get("y", 0) or 0),
            w=int(r.get("w", 1) or 1), h=int(r.get("h", 1) or 1),
            q=(r.get("q") or None), c=(r.get("c") or None),
            name=(r.get("name") or None), partial=bool(r.get("partial", False)),
        ))
    return out


def _clues(raw: list[dict]) -> list[probability_mod.Clue]:
    out = []
    for c in raw or []:
        out.append(probability_mod.Clue(
            kind=str(c.get("kind", "")), value=c.get("value"),
            quality=(c.get("quality") or None), category=(c.get("category") or None),
            cells=c.get("cells"), per_cell=bool(c.get("perCell", False)),
        ))
    return out


def _distribution(payload: dict) -> probability_mod.Distribution:
    return probability_mod.simulate(
        reveals=_reveals(payload.get("reveals")),
        clues=_clues(payload.get("clues")),
        sims=int(payload.get("sims", 2000) or 2000),
        seed=int(payload.get("seed", 42) or 42),
        # 粗粒度调用（只知道"已亮多少格"、不知道每件是什么）走这两个口。
        extra_cells=int(payload.get("extra_cells", 0) or 0),
        extra_value=int(payload.get("extra_value", 0) or 0),
    )


def _book(payload: dict) -> decision_mod.OpponentBook:
    book = decision_mod.OpponentBook()
    for row in payload.get("rival_quotes") or []:
        try:
            book.observe(int(row.get("top", 0)), float(row.get("ref", 0) or 0),
                         int(row.get("remaining", 0) or 0))
        except (TypeError, ValueError):
            continue
    return book


def _op_ping(payload: dict) -> dict:
    return {"algo_epoch": ALGO_EPOCH, "ops": list(SUPPORTED_OPS), "engine": "python-local"}


def _op_evaluate(payload: dict) -> dict:
    dist = _distribution(payload)
    return {"distribution": dist.summary()}


def _op_advise(payload: dict) -> dict:
    dist = _distribution(payload)
    cap = payload.get("cap")
    if cap is None:
        cap = int(dist.quantiles.get("p75") or 0)
    advice = decision_mod.optimal_bid(
        dist, _book(payload), cap=int(cap),
        remaining=payload.get("remaining"),
        step=int(payload.get("step", decision_mod.BID_STEP_DEFAULT)),
        start_bid=int(payload.get("start_bid", 600_000)),
        min_profit=float(payload.get("min_profit", 0) or 0),
    )
    return {"distribution": dist.summary(), "advice": advice.summary()}


def _op_clue(payload: dict) -> dict:
    """对每个候选线索给出的"值不值"——没有结果分布的一律标记 unsupported。"""
    dist = _distribution(payload)
    cap = int(payload.get("cap") or dist.quantiles.get("p75") or 0)
    book = _book(payload)
    rows = []
    for opt in payload.get("options") or []:
        outcomes = []
        for oc in opt.get("outcomes") or []:
            outcomes.append((float(oc.get("p", 0) or 0), _distribution(oc.get("payload") or payload)))
        if not outcomes:
            rows.append({"title": opt.get("title", ""), "supported": False,
                         "reason": "没有可枚举的结果分布"})
            continue
        res = decision_mod.voi_by_outcomes(
            dist, outcomes, cost=float(opt.get("cost", 0) or 0), book=book, cap=cap,
            remaining=payload.get("remaining"),
            step=int(payload.get("step", decision_mod.BID_STEP_DEFAULT)),
            start_bid=int(payload.get("start_bid", 600_000)),
        )
        res["supported"] = True
        res["title"] = opt.get("title", "")
        rows.append(res)
    rows.sort(key=lambda r: r.get("voi", float("-inf")), reverse=True)
    return {"clues": rows}


_OPS = {"ping": _op_ping, "evaluate": _op_evaluate, "advise": _op_advise, "clue": _op_clue}


def handle(line: str) -> dict:
    try:
        req = json.loads(line)
    except ValueError:
        return {"id": None, "ok": False, "error": "bad json"}
    rid = req.get("id")
    op = str(req.get("op") or "")
    fn = _OPS.get(op)
    if fn is None:
        return {"id": rid, "ok": False, "error": f"unknown op {op!r}"}
    try:
        return {"id": rid, "ok": True, "result": fn(req.get("payload") or {})}
    except Exception as exc:  # noqa: BLE001 - 引擎内部错误一律降级，不抛给插件
        return {"id": rid, "ok": False, "error": f"{type(exc).__name__}: {exc}"}


def main(argv: list[str] | None = None) -> int:
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        out.write(json.dumps(handle(line), ensure_ascii=False) + "\n")
        out.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
