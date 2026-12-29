"""clues 模块判据：排序、选购、场次反推、可信度阈值。"""
from __future__ import annotations

from auction_omni import clues, const


def test_avg_and_outline_beat_bare_category():
    """"均价"是真线索类型（上游 kind=avg_price），不能再被当成 0 分。

    旧断言写的是「轮廓 > 均价」，那是在均价压根认不出的年代成立；
    认出之后按信息量应是 均价(70) > 轮廓(60) > 光秃秃的品类(35)。
    """
    assert clues.score_clue("某品类的轮廓") > clues.score_clue("某品类")
    assert clues.score_clue("某品类均价") > clues.score_clue("某品类的轮廓")


def test_exact_is_best():
    assert clues.score_clue("显示全部信息") > clues.score_clue("显示品质")


def test_unrecognised_scores_zero():
    assert clues.score_clue("") == 0
    assert clues.score_clue("与藏品无关的一句话") == 0


def test_rank_orders_by_score_then_price():
    cards = [
        {"text": "某品类", "price": 1000},
        {"text": "某品质轮廓", "price": 3000},
        {"text": "某品质轮廓的另一条", "price": 1000},
    ]
    ranked = clues.rank_clues(cards)
    assert ranked[0]["price"] == 1000            # 同分优先便宜的
    assert ranked[-1]["text"] == "某品类"          # 低分（35）排最后


def test_pick_skips_over_budget_and_unknown():
    cards = [
        {"text": "显示全部信息", "price": 99999},
        {"text": "某品质", "price": 500},
        {"text": "无关文本", "price": 100},
    ]
    picked = clues.pick_clue(cards, max_price=1000)
    assert picked is not None and picked["price"] == 500


def test_pick_returns_none_when_all_over_budget():
    assert clues.pick_clue([{"text": "显示全部信息", "price": 99999}], 1000) is None


def test_confidence_thresholds():
    assert clues.confidence_of(2 / 120) == "high"
    assert clues.confidence_of(5 / 120) == "mid"
    assert clues.confidence_of(40 / 120) == "low"


def test_infer_arena_from_price():
    """线索单价 → 规范场次名（public/upstart/tycoon），阈值 5500 / 1500。

    旧版断言写的是 "rich"，而整个仓库的规范键是 tycoon —— 那正是
    `canonical_arena("rich")` 缺席导致富豪场被降级成 public 的同一个坑。
    """
    assert clues.infer_arena(6000) == "tycoon"
    assert clues.infer_arena(5500) == "tycoon"
    assert clues.infer_arena(3000) == "upstart"
    assert clues.infer_arena(800) == "public"
    assert clues.infer_arena(0) is None
    # 外部别名必须与规范名指向同一场次，否则两套键会各自漂移
    assert const.canonical_arena("rich") == "tycoon"
    assert const.canonical_arena("luxury") == "tycoon"
    assert const.canonical_arena("nouveau") == "upstart"


def test_coverage_without_frame_is_conservative():
    cov = clues.board_coverage(None)
    assert cov.confidence == "low" and cov.unrevealed_ratio == 1.0
