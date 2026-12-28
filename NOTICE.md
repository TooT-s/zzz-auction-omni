# 第三方数据与来源

本插件是独立实现，不含其它仓库的源代码拷贝。以下**数据**来自公开仓库，
在此注明来源；若上游有更权威的条目，以游戏内实测为准。

| 文件 | 内容 | 来源 |
|---|---|---|
| `auction_omni/assets/auction-catalog.json` | 藏品图鉴（id/名称/类别/品质/尺寸/参考价，355 条） | [LLsetnow/ZenlessZoneZero-Auction-Advisor](https://github.com/LLsetnow/ZenlessZoneZero-Auction-Advisor) 的 `auction_advisor/assets/auction-catalog.json` |

算法与流程（0/1 背包上下界、双源仲裁、可信度台账、离线回放、帧差门控、
恢复导航、结算三裁判）均为本项目自行实现；对比分析与取舍记录见
`docs/` 下的仓库对比与整合蓝图。
