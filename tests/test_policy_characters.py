"""角色名识别（``policy.parse_characters``）测试。

这是"未标定数据"的入口：一旦把「优雅」「挽昼夜」这类普通词读成角色，M0 的选择
就会基于幻觉的对手分布做决策。所以这里几乎全部是**阴性**用例。
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from auction_omni import policy


def _row(text: str) -> SimpleNamespace:
    return SimpleNamespace(text=text)


class TestParseCharacters(unittest.TestCase):
    def test_exact_name(self) -> None:
        self.assertEqual(policy.parse_characters([_row("雅")]), ("雅",))

    def test_name_with_level_or_paren(self) -> None:
        rows = [_row("小光 Lv.3"), _row("雅（对手）"), _row("卡芙卡·主力")]
        # 顺序按**出现顺序**（不是 CHARACTERS 顺序）：大厅里谁先出现就先记谁
        self.assertEqual(policy.parse_characters(rows), ("小光", "雅", "卡芙卡"))

    def test_no_substring_false_positive(self) -> None:
        # 「优雅」含「雅」、「挽昼夜」含「挽昼」——都不算角色
        rows = [_row("优雅"), _row("挽昼夜"), _row("霓虹小光晕")]
        self.assertEqual(policy.parse_characters(rows), ())

    def test_dedupes_and_keeps_first_order(self) -> None:
        rows = [_row("雅"), _row("小光"), _row("雅 Lv.1")]
        self.assertEqual(policy.parse_characters(rows), ("雅", "小光"))

    def test_empty_and_garbage_rows(self) -> None:
        self.assertEqual(policy.parse_characters([]), ())
        self.assertEqual(policy.parse_characters(None), ())
        self.assertEqual(policy.parse_characters([_row(""), SimpleNamespace(), _row("   ")]), ())

    def test_longer_names_win_over_prefix(self) -> None:
        # 若将来加入以既有名字为前缀的角色，长名先试，避免只认出短名
        self.assertEqual(policy.parse_characters([_row("蕾米")]), ("蕾米",))


if __name__ == "__main__":
    unittest.main()
