# 数据来源与许可

| 文件 | 来源 | 说明 / 许可 |
| --- | --- | --- |
| `catalog.json` | [ArticulusTemporis/zzz-auction-tycoon-predictor](https://github.com/ArticulusTemporis/zzz-auction-tycoon-predictor) 的 `catalog-trimmed.json` | 355 件藏品（i/n/c/q/p/w/h：id/名称/品类/品质/价格/宽/高）。仓库为 MIT。原始数值为《绝区零》3.4 拍卖大亨图鉴数据（社区整理，DUKE 图鉴 / kinggod / ZZZGG 等上游），版权归原权利人，仅用于学习研究。本整合仅把它当作事实数据使用，未复制该仓库算法代码。 |
| `report.json` | 本整合项目自著 | 6 个仓库的源码级对比、评分与整合蓝图（控制台「仓库对比 / 整合蓝图」数据源）。 |

## 先验集（config.py）

- `cautious`：取自 [cautious233/zzz-auction-predictor](https://github.com/cautious233/zzz-auction-predictor) `catalog.py` 的 `VENUE_PROFILES`（富豪场 705 件补丁后拟合，新贵/大众为 3C 经验值；`value_decay_alpha` 0.14 / 0.65 / 0.65）。
- `zzzgg`：新贵场品质先验取自 Articulus 仓库中的 ZZZGG 84 局统计（C.252/B.281/A.310/S.148/Z.008），富豪/大众与 cautious 相同。
- 两者的冲突已在 `docs/01-repo-comparison.md` 记录；`dazhong` 的 Z=0.0 在引擎内平滑到 1e-6。

第三方项目均为独立仓库，本整合的实现为独立重写（clean-room 式借鉴公开思路与公式），未复制 GPL 代码。若后续并入任何 GPL-3.0 派生代码，整体需按 GPL-3.0 发布并移除与 MITNC 组件的混编。
