"""对手观测落盘（auction_omni.opponent_store）测试。

三条必须钉住的契约：坏行不许让整份历史消失、写失败不许抛、trim 之后最新的一定还在。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from auction_omni import decision, opponent_store


def _obs(rival: int, ref: float = 1_000_000.0, remaining: int = 3) -> opponent_store.Observation:
    return opponent_store.Observation(
        ts="2026-12-29T02:00:00+08:00",
        arena="upstart",
        remaining=remaining,
        rival_top=rival,
        ref_value=ref,
        match_id="m1",
    )


class TestRoundTrip(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "data" / "opponents.jsonl"

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_append_then_load_preserves_fields(self) -> None:
        store = opponent_store.OpponentStore(self.path)
        self.assertTrue(store.append(_obs(900_000)))
        rows = store.load()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].rival_top, 900_000)
        self.assertEqual(rows[0].remaining, 3)
        self.assertEqual(rows[0].match_id, "m1")
        self.assertEqual(rows[0].arena, "upstart")

    def test_missing_file_is_empty_not_error(self) -> None:
        self.assertEqual(opponent_store.OpponentStore(self.path).load(), [])

    def test_bad_lines_are_skipped_but_good_ones_survive(self) -> None:
        store = opponent_store.OpponentStore(self.path)
        store.append(_obs(700_000))
        with self.path.open("a", encoding="utf-8") as fh:  # 进程被杀的半行
            fh.write('{"ts": "2026-12-29", "rival_top": 12\n')
            fh.write('{"rival_top": "x", "ref": 1}\n')
            fh.write('{"rival_top": 5, "ref": 0}\n')      # ref 非法 → 丢
            fh.write("[]\n")                               # 非 dict → 丢
        rows = store.load()
        self.assertEqual([r.rival_top for r in rows], [700_000])

    def test_write_failure_returns_false_without_raising(self) -> None:
        # path 指向一个目录：open('a') 必然失败，但不许把异常抛给挂机主循环
        store = opponent_store.OpponentStore(Path(self._tmp.name))
        self.assertFalse(store.append(_obs(600_000)))


class TestReplay(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "opponents.jsonl"
        self.store = opponent_store.OpponentStore(self.path)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_replay_feeds_observations_into_book(self) -> None:
        for rival in (400_000, 800_000, 1_200_000):
            self.store.append(_obs(rival, ref=1_000_000.0, remaining=2))
        book = decision.OpponentBook()
        self.assertEqual(self.store.replay(book), 3)
        self.assertEqual(sum(len(v) for v in book.buckets.values()), 3)
        self.assertIn(2, book.buckets)

    def test_replay_limit_keeps_the_newest(self) -> None:
        for rival in (100_000, 200_000, 300_000):
            self.store.append(_obs(rival))
        book = decision.OpponentBook()
        self.assertEqual(self.store.replay(book, limit=2), 2)
        xs = [x for values in book.buckets.values() for x in values]
        self.assertEqual(len(xs), 2)
        self.assertNotIn(0.1, [round(x, 3) for x in xs])  # 最老的那条被丢掉

    def test_replay_zero_limit_replays_nothing(self) -> None:
        self.store.append(_obs(500_000))
        book = decision.OpponentBook()
        self.assertEqual(self.store.replay(book, limit=0), 0)
        self.assertEqual(book.buckets, {})


class TestTrim(unittest.TestCase):
    def test_trim_keeps_the_last_n(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "opponents.jsonl"
            store = opponent_store.OpponentStore(path, max_lines=2)
            for rival in (100_000, 200_000, 300_000, 400_000):
                store.append(_obs(rival))
            self.assertEqual(store.trim(), 2)
            self.assertEqual([r.rival_top for r in store.load()], [300_000, 400_000])

    def test_trim_on_empty_file_is_zero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = opponent_store.OpponentStore(Path(tmp) / "nope.jsonl", max_lines=2)
            self.assertEqual(store.trim(), 0)


if __name__ == "__main__":
    unittest.main()
