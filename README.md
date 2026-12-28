# 拍卖大亨 · 全能一条龙（auction_omni）

公开仓库：<https://github.com/TooT-s/zzz-auction-omni>

绝区零「拍卖大亨」一体化插件：**行情监控 → 盘面/终拍感知 → 估值与决策 → 自动执行 → 账本对账 → 看板与异常恢复**，
并内置 **v1.1.0 决策桥服务端**，因此不再依赖闭源的「预测器」进程。

> 默认 `dry_run=True`：装好就能跑，但**只观测、只记账、不点击**。要真的出价需要显式关闭
> `dry_run`，并先按 `docs/03-验证与验收.md` 做一遍点击坐标标定。

## 安装

插件**平铺**放成一层，插件根目录名必须等于 `APP_ID`（`auction_omni`）：

```
<一条龙根>/
└── plugins/
    └── .dev/
        └── auction_omni/                 # 插件根 = 包名（= APP_ID）
            ├── factory.py                # 工厂：类必须**定义**在这个文件里
            ├── const.py                  # 常量：APP_ID / APP_NAME / 场次表
            ├── plugin.json               # 展示元数据：作者 / 版本 / 主页 / 封面
            ├── auction_omni_app_setting.py  # 设置页（*_app_setting 自动发现）
            ├── app.py config.py bridge.py … # 其余模块全部平铺在同一层
            └── engine/                   # 决策层子包（无 IO、可单测）
```

三条硬规则（任何一条不满足都**不会报错**，只是插件不出现，详见
[docs/10](docs/10-设置页与角色名册.md)）：

1. 插件目录**第一层**必须同时有 `factory.py` 与 `const.py`（放进子包里不算）；
2. 目录名必须等于 `const.APP_ID`；
3. 工厂类必须**定义在** `factory.py`（`__module__` 要等于 `auction_omni.factory`），
   从别处 import 一个类过来不算。

自检：`D:\zzz\.venv\Scripts\python.exe scripts/check_onedragon_discovery.py`（闸门第 5 步）。

* 打开一条龙 → 插件管理 → 刷新，应看到「拍卖大亨 · 全能一条龙」；
* `.dev` 只影响**加载优先级**，不影响配置与数据（配置仍在 `config/<实例>/<组>/auction_omni.yml`，
  数据在 `plugin_data/auction_omni/`）；
* 与商店版 `auction_afk` / `auction_tycoon_zzz` **不要同时启用**：三个都抢同一局游戏的键鼠，
  同一时间只跑一个。

### 跑之前把游戏窗口切到前台

导航与出价都靠真实键鼠事件。**Unity 会忽略后台 `PostMessage`**，所以：

* 游戏窗口保持前台（可以被别的窗口盖住，但不能最小化，也不能让一条龙开「后台模式」跑）；
* 一条龙里如果开了后台模式（`background_mode=True`），插件会退回消息投递，
  这时 `events.jsonl` 的 `click_nav` 行里 `mode` 会是 `OD_BG_VIRTUAL` 且多半 `effect=false`——
  看到这两个值同时出现就是"点没送达"，切回前台即可；
* 想确认某一下到底有没有生效，看 `click_nav` 的 `effect`（前后帧指纹是否变化）；
  `effect=false` 时会自动存一张带十字的截图到 `plugin_data/auction_omni/nav_snapshots/`。

## 目录

| 路径 | 作用 |
|---|---|
| `auction_omni/app.py` | 单节点轮询状态机：读盘 → 决策 → 执行 → 结算 |
| `auction_omni/bridge.py` | v1.1.0 决策桥（进程内 HTTP）+ 看板 API |
| `auction_omni/intents.py` | 执行意图账本：写前幂等、两阶段余额对账、崩溃恢复 |
| `auction_omni/watchdog.py` | 异常巡检：掉线/房间异常/黑屏/长时间未知 的分类与升级 |
| `auction_omni/recovery.py` | 恢复导航：卡住判据 → 语义动作（关弹窗/关遮罩/回大厅/停手），带幂等键 |
| `auction_omni/vision_gate.py` | 帧差门控与粗判盘面：画面没变就不重跑决策，黑屏单独识别 |
| `auction_omni/valuation.py` | 藏品估值上下界（0/1 背包精确解），配图鉴 `assets/auction-catalog.json` |
| `auction_omni/strategy.py` | 报价策略：insurance / cover / gradual，统一走开价与最低一口 |
| `auction_omni/truth.py` | 预测可信度台账：每局回头对账，按命中率收窄/放宽估值区间 |
| `auction_omni/accounting.py` | 结算对账：多源取权威值、串局判据、余额偏差三裁判 |
| `auction_omni/backtest.py` | 离线回放：按风格比较局数/胜率/单位时间收益/异常率 |
| `auction_omni/decision.py` | 决策层：期望收益出价、对手分布（归一化 + 收缩）、两维帕累托、线索 VOI |
| `auction_omni/lattice.py` | 整数格点：从图鉴实测 gcd 推出每品质量子，把"均价 ± 半格"变成整数区间 |
| `auction_omni/guardrail.py` | 四道硬护栏：上限 / 单一局最大亏损 / 感知置信度 / 超价惩罚（默认全关） |
| `auction_omni/lut.py` | 查表：只按"亮了几格"预计算剩余未知部分的价值（服务线索未解析档，不替代 MC） |
| `auction_omni/engine_worker.py` | 外部算子的本地实现：stdio 单行 JSON，op = ping/evaluate/advise/clue |
| `auction_omni/engine_client.py` | 外部算子客户端：2.5 s 超时、崩溃重起一次、失败一律返回 None（调用方必须降级） |
| `auction_omni/config.py` | 场次、策略、风控档、点击开关、桥与看板端口 |
| `auction_omni/const.py` | 场次表格（步长/起拍/门票）、终拍 ROI、状态文案 |
| `auction_omni/engine/` | 估值与决策引擎（纯标准库 + numpy，含 3000 次情景模拟、Clue RL 阈值、CVaR 风控） |
| `scripts/validate.py` | 离线校验（8 项，不需要游戏） |
| `scripts/backtest.py` | 账本回放 CLI：`--data <plugin_data> --json` |
| `scripts/fetch_partial.py` | 大仓库源码兜底抓取（tarball 截断时逐文件下） |
| `docs/` | 六仓库对比、整合蓝图、验证与验收 |

## 估值与出价（本插件的核心差异）

别人给一个估值数字，这里给一个**区间**：`[下界, 上界]`。盘面只暴露"几格、
什么类别"，真实成交价取决于具体是哪几件藏品，一个数会把"不知道"伪装成"知道"。

* 估值：`valuation.subset_bounds` 用 0/1 背包对图鉴候选做**精确**子集求解，
  容量凑不出精确解时返回 `exact=False` 并退回均值（不编造精度）。
* 可信度：`truth.TruthLedger` 每局把"预测 vs 实际"记一行，命中率换算成
  0.3–1.0 的权重，`shrink()` 用权重把区间收窄或放宽——预测越准，出价越敢贴边。
* 出价：`strategy.plan_final_bid` 先算走开价 `min(上界 − 准备金, 预算 − 已花)`，
  再按风格给目标；`insurance/cover/gradual` 是三种风险姿态，不是一个数字旋钮。
* 仲裁：插件自己算的那一版与引擎的票**取小**，任一源说"不该出"就停。
* 回放：`backtest.replay` 只读账本，按**单位时间收益**排序——挂机的真实指标。

## 决策桥（对外兼容层）

默认监听 `127.0.0.1:8765`（与 `auction_afk` 的 `predictor_bridge.DEFAULT_BASE_URL` 一致，开箱即用）：

```
GET  /health                  → {"ok":true,"algo_epoch":110,"requires_activation":false,...}
GET  /api/bridge/health       → 同上（afk 的 check_predictor_compatibility 读这个路径）
POST /api/bridge/onedragon    → v1.1.0 决策信封（终拍上限三态、busy/provisional/committed）
GET  /api/dashboard           → 行情、账本、守卫、巡检快照
```

`/health` 里 `bridge_compatible=true`、`version=1.1.0`、`min_plugin_version=1.1.0`、
`contract_version=1.1.0`、`algo_epoch=110` 五项是 afk 侧兼容性门禁的输入；任一不符，afk 会
按设计 fail-closed 停手，而不是带着错误假设出价。

契约硬约束（实现见 `bridge.build_envelope`）：

1. `/health` 必须给 `algo_epoch=110`，且**永不**返回 403（本地即已激活）；
2. 终拍上限是三态的：`>0` 可出价、`==0` 明确停手、`null` 上限不可用；
3. `busy` / `provisional` / 未 `committed` 的决定一律 `trade_allowed=false`；
4. 引擎抛异常时信封给 `ok=false` 且 `trade_allowed=false`（不确定就不许成交）。

## 安全默认值

| 开关 | 默认 | 含义 |
|---|---|---|
| `dry_run` | `True` | 不点击，只观测 |
| `allow_confirm_dialog` | `False` | 出价确认弹窗不自动点 |
| `verification_required` | 恒 `True` | 点击前必须用新截图复核价格 |
| `max_total_loss` | `0`（关） | 可设累计净亏损熔断 |
| `bridge_enabled` | `True` | 桥绑不上只记警告，不影响挂机 |

## 离线校验

```powershell
D:/python.exe scripts/validate.py     # 期望 8/8 通过，退出码 0
D:/python.exe -m pytest tests -q      # 期望 201 passed, 2 skipped（需带 PYTHONPATH=插件目录的**父目录**，cwd 不能在插件目录）
D:/python.exe scripts/probability.py <输入.json>   # 盒值分布（--bins 看全部分箱）
```

一条命令跑完上面三道（**提交前就用这个**）：

```powershell
D:/python.exe scripts/gate.py   # 编译 88 个文件 → pytest(门槛 198) → validate 8/8 → 设置弹窗 32/32（含滚动容器）→ 一条龙发现，全绿才 exit 0
# 注意用 D:/python.exe：游戏 venv(D:\zzz\.venv) 里没有 pytest，用它跑闸门会在 [2/5] 报
# "No module named pytest"（实测 exit=1，0 条通过）。venv 只在 [4/5] 当 --qt-python 用。
D:/python.exe scripts/calibrate.py    # 真局演练后：倒计时读数分布 / 推迟次数 / 各段耗时（只读报告）
```

闸门的判据只认退出码；唯一例外是测试条数门槛（`--min-tests`），因为"删掉一批测试仍然
exit=0"是这类闸最容易被悄悄绕过的方式。`.github/workflows/ci.yml` 在 push/PR 上跑同一份
脚本（Python 3.10 与 3.12 两档），并附一条**反向对照**：把门槛提到不可能满足的值，
闸门必须失败——闸门自己也要被验一次。CI 只申请 `contents: read`，不碰 secrets。

不依赖游戏、不依赖一条龙运行期，覆盖：可编译、意图幂等、崩溃恢复、余额对账、异常巡检、
信封字段、引擎异常降级、决策桥 HTTP 往返。

## 设置弹窗与角色名册

* **设置弹窗**：插件目录根下 `auction_omni_app_setting.py`，文件名以 `*_app_setting` 结尾
  即被 `app_setting_manager` 自动发现（模块里**只能有一个** `AppSettingProvider` 子类）。
  现在 32 张卡：场次 / 策略 / 风险档 / 代理人 / 12 个开关 / 9 个整数 / 4 个小数 / 终拍风格 /
  引擎命令。风险项默认一律"不动手"（`dry_run=True`、`auto_recovery=False`、
  `timing_gate=False`、`guardrail=False`、`common_value_shrinkage=0`）。
  **踩过的坑**：`AdapterInitMixin` 用 `QTimer.singleShot(0, …)` 异步套值，init 完立刻读
  控件拿到的是最小值。`scripts/check_settings_page.py` 把顺序写死（build → init_config →
  processEvents → 逐卡比对），并作为闸门第 4 步跑；没有 Qt 的解释器会明确 `skip`，不算通过。
  变异自检：把 `dry_run` 卡绑到 `guardrail` 字段 → `DIFF dry_run: 卡片=False 配置=True`、exit 1；
  还原后 `ALL MATCH`、exit 0。
* **面板为什么可能"静默不出现"**：管理器用 `resolve_module_name(file, source, base_dir)` 算
  模块名，DEV/THIRD_PARTY 时 `base_dir` 是 `plugins/.dev` 而不是插件目录——模块名带连字符、
  插件目录也不在 `sys.path`，页面里的 `import auction_omni` 就 `ModuleNotFoundError`。
  页面模块顶部因此按 `__file__` 补了一次 `sys.path`，并加 `scripts/check_loader_discovery.py`
  以**子进程**复现管理器加载路径（同进程已被 `sys.path` 污染，验不出来）。三臂实测：基线
  `DISCOVERABLE` exit 0 / 兜底路径改坏 → `ModuleNotFoundError`、`LOADER_NOT_DISCOVERABLE`
  exit 1 / 还原 exit 0。
* **角色名册**（`policy.CHARACTERS`，12 位，源自社区资料、**未在游戏内逐条确认**）：
  小光（叶瞬光）/ 雅（星见·雅）/ 妮可（妮可·德马拉）/ 南宫（南宫羽）/ 挽昼 / 赛维里安 /
  菲欧妮 / 卡芙卡 / 蕾米（蕾米埃尔·丹）/ 艾莲（艾莲·乔）/ 薇薇安（薇薇安·班希）/ 佩洛伊斯（佩佩）。
  `parse_characters` 按**最长别名优先**匹配后归一到短名；`BASE_SCORE`、`AGGRESSION`、
  `CHARACTER_MECHANICS` 是选角色与 M6 先验，只进日志与排序，实盘统计可用 `base_scores=` 覆盖。

## 盒值分布（预测层）

出价决策要的不是"一个估值"，而是 `P(盒值 ≥ 出价)`。`auction_omni/probability.py` 用
蒙特卡洛给分布：采样池按 `品质先验 / (占格^0.35 × 单价^0.14)` 归一，盒结构用
三角分布 (84, 96, 110) 定目标占格，另有 6% 退化盒（≤4 件，盘面已揭示 ≥5 件时不存在），
常规盒再按 low/mid/high（0.66/0.12/0.22）抽一个"价值盘"。

两类约束分开处理，这是它的关键：

* **硬约束**（品质/品类件数、品质/品类总价）——总价用"扣掉采样和、加上线索值"精确替换；
* **软约束**（均价、每件每格均价）——按对数高斯似然给样本加权，不淘汰样本
  （线索本身可能读错，把"可能读错"当成"不可能"会让分布假性收窄）。

校准证据在 [docs/05-概率层校准.md](docs/05-概率层校准.md)：同一份 355 件图鉴，
本实现空盘均值 5.65M 对上上游 `valuation.simulate` 的 5.52M（差 2%）；
12 条线索的示例上均值 10.12M 对上游 `probability-api` 的 10.43M（差 3%）。

> 上游自己的两个模块对空盘给出 5.52M 与 10.33M 两个值（差 1.87×）。
> 本项目采用与 `valuation`（也与其"价值盘 3.7~11.7M"直播区间）一致的口径。

运行期接入是**粗粒度**的：只把"已亮格数"当作盒内已占格，抽剩余未知件，
`price_model` 事件里记 `p_win`。`min_win_prob` 默认 0 = 只记录、不否决——
真机标定与后验命中率攒够之前，分布层没有资格拦一手出价。

## 决策层：期望收益出价

有分布之后，出价不该再是"上界 × 比值"。本项目只用一条口径：

```
E[profit](b) = P_win(b) · (E[V] − b)
```

在 `[底价, 走开价]` 的合法阶梯上取最大，`P_win` 由对手模型给：对手最高出价按
`出价 / E[V]` 归一化、按剩余轮次分桶，再用 `n/(n+4)` 向 logistic 先验收缩
（先验中点 0.62，保证最优点落在区间内部而不是贴着底价）。

* 只降不升：本层允许把计划价往下调，绝不往上抬——首次上线要能一键回退；
* 全部只记日志：`bid_optimizer` 事件带 `bid / expected_profit / p_win / p_loss`；
* 两维帕累托（期望收益 ↑ / 亏损概率 ↓）用来显式化风险取舍，不做五维玩具图；
* 线索"值不值得买"用 `VOI = Σp·DV(后验) − DV(先前) − 成本`，给不出结果分布就标
  `unsupported`，不编数字。

推导前提、为什么不需要 API key、Rust 算子该做哪两件事，全写在
[docs/06-决策层与外部算子.md](docs/06-决策层与外部算子.md)。

为什么不做 CFR / 对手建模 / 离线 RL，以及"零训练最小内核"砍到哪一层、
哪些验收指标现在能验哪些验不了，写在
[docs/07-零训练最小内核.md](docs/07-零训练最小内核.md)。

### 离线回放：出价公式不是杠杆

`scripts/offline_auction.py` 在同一份信念下比较三种出价规则（`fixed70` / `argmax` / `tight`），
三种信息状态（`empty` / `half` / `clued`）、三种场次、可复现随机种子。结论是量化的：

* 三种规则的净利差异 **< 1%**——`argmax` 能把胜率从 13.3% 提到 17.0%，净利反而更差；
* 对手按**实值**成比例出价、我方按**分布**出价的场里，**赢时毛利恒为负**（−0.86M ~ −2.84M/局）
  ——赢下来的必然是"实值低于出价"的那侧（逆选择）；
* 抬高信念均值而不收窄区间会更亏：`empty` −147,929/局 → `half` −214,858/局。

所以判据从"期望收益为正"改成"能证明的**最低**值是否已高于出价"，落成 R5 闸
`value_floor_margin`（默认 0=关，建议 0.10）。实验设计、九行结果表、五条结论与"不能证什么"
都在 [docs/08-离线回放.md](docs/08-离线回放.md)。

## 外部算子（可选）

重算可以搬到插件之外的进程，协议是每行一个 JSON：

```
-> {"id": 1, "op": "advise", "payload": {"cap": 4500000, "extra_cells": 12}}
<- {"id": 1, "ok": true, "result": {"distribution": {...}, "advice": {...}}}
```

`use_engine=false`（默认）时完全不走这条路；打开后超时 2.5 s、崩溃重起一次、
仍失败就返回 `None`，插件用本进程的结果继续出价。想换 Rust 算子只需把
`engine_command` 指到那个可执行文件——协议不变，插件不用改一行。

## 推送与发布

正常网络直接 `git push`。本机到 `github.com:443` 的 git 通道会间歇被重置
（`Recv failure: Connection was reset` / `Could not connect … after 21 s`），
而 `api.github.com` 仍 200，这时用：

```powershell
$env:GH_TOKEN = 'ghp_…'          # 需要 contents:write
pwsh -File scripts/push_rest.ps1 -DryRun   # 先看差异：+ 上传 / - 删除
pwsh -File scripts/push_rest.ps1           # 真推

**必须用 `pwsh`（PowerShell 7），不要用 `powershell`（5.1）**：脚本里有中文，
5.1 会按 GBK 读 UTF-8 源码并报 `Missing closing '}'`（ParserError，不是脚本逻辑错）。
同理，`gate.py` 请用 `D:/python.exe`——`.venv` 里没装 pytest，用它会得
`[2/5] 测试：exit=1 通过 0 条`。
```

它走 Git Data API：`ls-tree` 比 blob sha → 上传差异 blob → 建 tree（`base_tree`=远端 tree）
→ 建 commit（作者/提交者/时间/消息**按字节照抄本地提交**）→ `PATCH ref`。因为 commit sha
由 tree/parent/元数据/消息共同决定，**远端 sha 会等于本地 sha**，网络恢复后普通 `git push`
仍是 fast-forward。实测 2026-12-29：`[ok] 远端与本地一致：1ea6d86`，API 复查 108 个文件。

两个已经踩过的坑（都由 `-DryRun` 先抓到）：

1. `git ls-tree` 默认 `core.quotepath=true`，中文路径输出成 `"docs/01-\346\234…"`，与 API 的真实
   UTF-8 路径对不上 → 会被判成"远端有本地没有"，于是先删再建一堆同内容不同名副本。脚本强制
   `core.quotepath=false`，并在路径仍带引号时直接抛错。
2. 提交消息必须按字节取（`git cat-file commit` 原始字节切 `\n\n`）。用行数组 `join` 会丢尾部
   换行 → commit sha 对不上，远端与本地就此分叉（第一次就是这么失败的：远端 `d0fd081`）。
