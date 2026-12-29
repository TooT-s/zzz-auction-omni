"""逐局复盘的判据：一局一行账，读错一个数就整局失真。"""

import importlib.util
import json
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
if str(PLUGIN_DIR) not in sys.path:
    sys.path.insert(0, str(PLUGIN_DIR))

# 直接按文件加载：插件目录名是 `.dev`（不是合法包名），走 import 语句会被
# pytest 的包解析带走，加载成 `zzz.plugins.dev...` 之后 `match_review` 就找不到了。
_spec = importlib.util.spec_from_file_location(
    "auction_omni_match_review_under_test", PLUGIN_DIR / "match_review.py"
)
assert _spec and _spec.loader
_mod = importlib.util.module_from_spec(_spec)
# dataclass 要按 __module__ 回查 sys.modules；不登记就会 AttributeError。
sys.modules[_spec.name] = _mod
_spec.loader.exec_module(_mod)

parse_events = _mod.parse_events
render = _mod.render
review_text = _mod.review_text
to_record = _mod.to_record
verdict = _mod.verdict


def _lines(*events):
    return [json.dumps(e, ensure_ascii=False) for e in events]


def _base(match_id="m1"):
    return [
        {"ts": "2026-12-29 20:00:00", "kind": "match_open", "match_id": match_id},
        {"ts": "2026-12-29 20:00:05", "kind": "phase", "phase": "LOBBY", "round_num": 1, "balance": 9000000},
        {"ts": "2026-12-29 20:00:30", "kind": "phase", "phase": "FINAL_BID", "round_num": 4},
    ]


def test_settled_match_keeps_truth():
    rows = _base() + [
        {"ts": "2026-12-29 20:01:00", "kind": "degraded_clue", "price": 1000, "score": 60, "clicked": True},
        {"ts": "2026-12-29 20:01:10", "kind": "degraded_clue", "price": 0, "score": 90, "clicked": False},
        {"ts": "2026-12-29 20:02:00", "kind": "bid_attempt", "target": 200000, "clicked": True, "bid_spend": 200000},
        {"ts": "2026-12-29 20:03:00", "kind": "settlement_parsed", "won": True,
         "box_value": 284100, "winner_spend": 231800, "winner_net": 52300},
        {"ts": "2026-12-29 20:03:01", "kind": "settlement", "net": 52300},
    ]
    m = parse_events(_lines(*rows))[0]
    assert m.match_id == "m1"
    assert m.rounds == 4
    assert m.capital == 9000000
    assert m.clue_spend == 1000  # 只有 clicked=True 的算钱
    assert m.bid_spend == 200000
    assert m.our_net == 52300
    assert m.settled is True
    assert "赢下且赚钱" in verdict(m)


def test_animating_only_is_not_settled():
    rows = _base() + [
        {"ts": "2026-12-29 20:03:00", "kind": "settlement_animating",
         "signature": "盲盒价值|获拍者花费|268,800|363,800"},
    ]
    m = parse_events(_lines(*rows))[0]
    assert m.settled is False
    assert "未定稿" in verdict(m)
    assert "动画未停" in render(m)


def test_no_bid_but_box_known():
    rows = _base() + [
        {"ts": "2026-12-29 20:03:00", "kind": "settlement_parsed", "won": None,
         "box_value": 50000, "winner_spend": 40000, "winner_net": 10000},
    ]
    m = parse_events(_lines(*rows))[0]
    assert m.attempted is None
    assert "未出价" in verdict(m)


def test_box_far_below_our_bid_is_flagged_as_escape():
    rows = _base() + [
        {"ts": "2026-12-29 20:02:00", "kind": "bid_attempt", "target": 297565, "clicked": True, "bid_spend": 297565},
        {"ts": "2026-12-29 20:03:00", "kind": "settlement_parsed", "won": False,
         "box_value": 268800, "winner_spend": 363800, "winner_net": -95000},
    ]
    m = parse_events(_lines(*rows))[0]
    assert "避险" in verdict(m)


def test_two_matches_are_split_by_match_open():
    rows = _base("a") + [{"ts": "2026-12-29 20:03:00", "kind": "settlement_parsed", "won": False,
                          "box_value": 100000, "winner_spend": 120000, "winner_net": -20000}]
    rows += _base("b")
    matches = parse_events(_lines(*rows))
    assert [x.match_id for x in matches] == ["a", "b"]
    assert "第 1 局 a" in review_text(matches)
    assert "第 2 局 b" in review_text(matches)


def test_bad_lines_are_skipped_not_fatal():
    raw = ["{这不是 json", "", json.dumps({"ts": "t", "kind": "match_open", "match_id": "x"}),
           json.dumps(["list", "not", "dict"])]
    matches = parse_events(raw)
    assert len(matches) == 1 and matches[0].match_id == "x"


def test_record_is_json_serialisable():
    rows = _base() + [
        {"ts": "2026-12-29 20:02:00", "kind": "bid_attempt", "target": 1000, "clicked": True, "bid_spend": 1000},
        {"ts": "2026-12-29 20:03:00", "kind": "settlement", "net": -1000},
    ]
    m = parse_events(_lines(*rows))[0]
    rec = to_record(m)
    assert json.loads(json.dumps(rec, ensure_ascii=False))["match_id"] == "m1"
    assert rec["settled"] is False  # settlement 摘要不算真值
    assert rec["our_net"] == -1000
