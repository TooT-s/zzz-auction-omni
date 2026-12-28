# 09 · CA-EBEP 设计文档的落地映射

对应外部设计稿：`CA-EBEP-拍卖大亨决策系统设计`（1020 行，34 KB）。
本文只做一件事：**把它拆成"已实现 / 部分实现 / 未实现 / 未确认"**，并给出每条的
代码位置与还缺什么。状态以本仓库代码为准，不以设计稿的里程碑为准。

## 1. 模块映射表

| 设计稿模块 | 状态 | 代码位置 | 还缺什么 |
|---|---|---|---|
| M0 角色选择器 | **已实现（算法）+ 未接入** | `auction_omni/policy.py::choose_character` | `BASE_SCORE` 与 `ruin_probability` 是未标定先验；大厅没有"选角色"点击路径 |
| M1 感知与状态跟踪 | **部分实现** | `state_parser.py`、`vision_gate.py`、`board.py`、`lobby.py`、`policy.parse_characters`（12 人名册 + 别名） | §4.3 的 `CharacterState` 只到"识别出是哪位角色"（名字/机制/先验进日志与排序），**没有**解析已揭示技能；线索矛盾检测只到"字面冲突" |
| M2 角色条件信念引擎 | **部分实现** | `probability.py`（`Clue` + `_hard_intervals` + `tightened`） | 没有"按角色技能改写先验"；三种规模的精确推断只做了小规模（枚举 → 区间收紧） |
| M3 对手模型 | **已实现并落盘** | `decision.py::OpponentBook`、`opponent_store.py::OpponentStore` | 观测写 `data/opponents.jsonl`（坏行跳过、写失败不抛），启动回放最近 2000 条；`fit_rival_distribution` 仍未接 |
| M4 CFR 均衡策略 | **未实现** | — | 需要设计稿 §6.1 的模拟器与自博弈训练；本仓库明确不做训练 |
| M5 策略融合 | **部分实现** | `policy.py::blend_bids` | 只融合"出价金额"，没有动作分布；§5.1/5.2 的 VOI 与"赢者诅咒"条件化未实现 |
| M6 决策优化与风险 | **部分实现（已接入终拍路径）** | `policy.py::degrade`、`app.py::_execute_decision`、`guardrail.py`（五道硬闸）、`accounting.py` | 只喂了 `balance/entry_fee/consecutive_losses` 三项；`perception_confidence / belief_entropy / opponent_aggression` 还没有可信来源 |
| M7 护栏与执行 | **已实现** | `guardrail.py`、`intents.py`、`bridge.py` | 点击坐标标定（P1-12）仍需实机 |
| M8 离线 LLM | **未实现** | — | 需要 API key 与脱敏管线；本仓库不做联网 |

## 2. 子决策映射

| 设计稿条目 | 状态 | 说明 |
|---|---|---|
| §5.1 线索购买 VOI | 部分 | `lattice.py::expected_info_gain` 给的是"信息量"，不是"钱"；换成 `VOI(o)=E[U|o]−E[U]−cost` 需要按线索逐项重采样，成本 O(线索数 × sims) |
| §5.2 珍贵线索拍卖（共同价值） | 未实现 | 需要在拍卖里用 `E[U|win,b]`；现在线索拍卖只记录，不参与出价 |
| §5.3 提前抢拍（实物期权） | 部分 | `viewer.py` 有抢拍 ROI 与可抢窗口，但没有 `V_preempt > V_wait` 的期望比较 |
| §5.4 最终出价解析优化 | **已实现** | `decision.py::optimal_bid` 在离散步长上取 `E[U(b)]` 最大，与设计稿同构 |
| §5.5 出价时机 | **已实现（函数）+ 未接入** | `policy.py::should_fire`；倒计时读数没进 OCR 字段，因此实际仍按"决策即点"执行 |

## 3. 延迟预算（设计稿 §8）

设计稿要求四段预算；`timing.py` 现在实测六段（`capture / ocr / board / decide / bridge / act`），
每轮落一条 `perf` 事件，`verdict` 三态 `ok / warn / over`，超预算只告警不改变行为。
真机采样后把实测值回填到 `config.latency_budget_ms` 与本文 §4。

## 4. 已经拿到的本地数（不是真机数）

| 项 | 值 | 来源 |
|---|---|---|
| 离线回放：新贵场固定出价净利/局 | −147,929 | `scripts/offline_auction.py`（docs/08） |
| 离线回放：大众场固定出价净利/局 | −136,294 | 同上 |
| 概率层：空箱均值（我实现） | 5,654,297 | `docs/05` |
| 概率层：空箱均值（上游 tycoon-predictor） | 5,520,734 | `docs/05` |
| 单测条数 / 契约条数 | 119 / 8 | `scripts/gate.py` |

## 5. 按性价比排的下一步

1. ~~把 `degrade` 接进终拍路径~~（**已完成**：`_execute_decision` 里先判降级，
   命中即落 `degrade` 事件并停手；`consecutive_losses` 在结算处按净收益正负累计）；
2. ~~倒计时字段接 OCR~~（**已完成**：`engine.onedragon_vision.countdown_from_rows` 在 ROI
   `(910,20,1010,100)` 里读 1~2 位数字并写 `countdown_sec`/`seconds_left`；`timing_gate`
   默认**关**——这个数字在真局里是"阶段剩余"还是"回合剩余"尚未标定，打开前先看
   `timing_defer` 事件的读数走势，别拿没标定的秒数去赌一手出价）；
3. **角色识别（部分完成）**：`policy.parse_characters` 只认"整行等于角色名或紧跟分隔符"
   （「优雅」「挽昼夜」不算），命中即落 `lobby_strategy` 事件并给出 `choose_character`
   的建议；**还没接进行为**——大厅是否显示对手角色、以及 M2 的 `CharacterState`
   （如"小光已亮出收藏/珠宝/服饰"）都还没在真局确认，只落日志不猜；
4. ~~对手模型落盘~~（**已完成**：`opponent_store.py` 写 `data/opponents.jsonl`，启动回放 2000 条）；
5. §5.1 的 VOI **缺"线索结果分布"来源**：`decision.voi_by_outcomes` 已实现，但调用方拿不出
   `outcomes=[(概率, 分布)]`，硬凑等于编数字，因此暂不接线；
6. ~~validate 的变异自检~~（**已完成**：`tests/test_validate_mutation.py` 对 4 条契约检查
   各植入一个变异并要求必红，另留一条"原版全绿"的阴性对照——没有后者，一个永远红的
   检查器也能过关）；
7. **开 `timing_gate` 的前置动作**（已备好工具）：真局跑一轮只观测，把 `data/events.jsonl`
   交给 `scripts/calibrate.py`，看 `countdown.missing_rate`（≥30% 就别开）与
   `perf.stages` 的 p95；读数的语义仍未标定，所以默认值是关。
8. CFR（M4）与离线 LLM（M8）都不做——它们要模拟器或 API key，属于本仓库的非目标。

## 6. 与设计稿的显式分歧（写下来，不偷偷偏离）

- 设计稿 M0 用 `matchup[c][field]` 作基础收益；本仓库没有模拟器，改用 `BASE_SCORE` 先验，
  并让调用方可用 `matchup`/`base_scores` 覆盖。测试里钉住了"`matchup` 不参与排序"这一现状，
  将来接上真矩阵时**必须同时改实现与那条测试**。
- 设计稿 M6 的"连续亏损 ≥ 3 局 → 降低风险预算"我实现为 `risk_scale=0.5`；论文式写法是
  动态 `λ`，但本仓库没有可调参的 CVaR 求解器，锁死一个比例更可验证。
