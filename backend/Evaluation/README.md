# Evaluation · metric_group_single_row

智能看板第一条端到端回归用例（DeepEval 承载、确定性判分，**整条流程一个结果**）。

固定起始草稿 + 用户原话「核心巡检指标总览，把这三个放到一行去」→ 确认前草稿
保持原样 → 页面出现可操作的「接受修改」按钮 → 点击接受 → 重新打开草稿。

**通过标准（唯一判据）**：原来的三个指标仍在原卡片里，按原顺序横向排成一行，
完整可见，其他卡片保持原样。排版以浏览器实际几何为准（屏幕 x 顺序、同排、
不重叠、不出卡片边界）；三项是否仍是原来的指标用草稿接口的实际预览载荷核对
（原始 `metricKey` + 数值；同名同值但换了指标身份同样判失败）。评分器给
score 0/1 的单一结果，`verdict.json` 的 `kind` 区分通过/业务红灯/取证问题/环境错误。

原始现场溯源：`sess_8311596a7304` / `trace_f2e7923b63434612`（10998 修改前草稿 +
冻结 previewContext；10999 原话，本轮按收口指示固定为逗号单行文本，见 fixture
`source.userMessageNote`）。

## 资产清单

| 文件 | 作用 |
| --- | --- |
| `test_metric_group_single_row.py` | DeepEval 入口：编排隔离后端 + 浏览器流程，`BaseMetric` 确定性判分，`assert_test` 执行 |
| `test_metric_group_single_row_judge_selfcheck.py` | 评分器自验：用与真实产物同结构的合成证据验证判分器（合格=1 分、换绑=0 分、裁切=0 分、占位符=0 分、缺证据=取证问题、超时+库内权威错误=业务红灯） |
| `metric_group_single_row/fixture_metric_group_single_row.json` | 固定用例：10998 修改前草稿 + 冻结 previewContext + 10999 用户原话（保留换行），已核查无凭据/无关会话数据 |
| `metric_group_single_row/seed_metric_group_single_row.py` | 播种脚本：**导入业务服务前**校验 `AI_SESSION_DB_PATH` 属于评测运行目录（否则终止）；新 sessionId/draftId 写入隔离库，快照带 `previewContext`，无待确认计划 |
| `metric_group_single_row/run_isolated_backend.py` | 隔离启动入口：导入 `app.main` **之前**把 `capability_catalog_service.CATALOG_PATH` 指进本次运行目录（`app.main` 导入期会 force 刷新能力目录，不重定向就会改写业务目录里已跟踪的 `app/agents/prompts/capability_catalog.generated.md`）；同样先校验库路径 |
| `metric_group_single_row/browser_flow_metric_group_single_row.json` | 浏览器流程模板（interact.mjs `--config`）：发送前读回 → 发送原话 → 等页面上真正出现可操作的「接受修改」按钮 → 接受前读回 → 点接受 → 重开页面记录三项的实际标识/可见文本/位置；所有等待内置于 eval 表达式（快速返回 null + 外层轮询），步骤总是返回结构化值 |
| `.venv/` | 评测 venv（只装判分依赖 deepeval；业务后端跑在既有环境 `/opt/anaconda3/bin/python3`） |
| `run_artifacts/mgsr_<ts>/` | 每次运行独立目录：`haewu.db`、`edit-trace/`、`backend.log`、`capability_catalog.generated.md`（运行内副本）、`browser/`（截图 + report.json）、`browser_flow_config.json`、`evidence.json`、`verdict.json` |

## 隔离环境（20261127 加固后）

- **每次运行**：生成唯一运行 ID（秒级时间戳 + 6 位随机后缀），运行目录
  `run_artifacts/<运行ID>/`、`haewu.db`、`sess_<运行ID>`、`draft_<运行ID>` 全部
  由**同一个 ID** 派生——同一秒重复启动也不会撞名，因此播种不做任何删除
  （不删同名草稿、不用 SQL 清旧消息）；数据库、追踪、诊断日志
  （`AI_BACKEND_LOG_PATH` + `AI_DIAGNOSTICS_DIR` → 运行目录 `diagnostics/`）、
  DeepEval 家目录与缓存（`DEEPEVAL_HOME` / `DEEPEVAL_CACHE_FOLDER`）、pytest 缓存
  （`-p no:cacheprovider`）全部在 Evaluation 内，旧运行产物保留。
- **真实 AgentScope 显式确认**：服务以 `AGENT_IMPL=agentscope` 启动（不依赖 .env 默认），
  证据采集器从 `backend.log` 提取 `impl=AgentScopeReportAgent` 行写入
  `evidence.agent`；发现 `FakeReportAgent` 或没找到实现记录会记取证问题。
- **业务生成文件保护**：跑前/跑后对 `capability_catalog.generated.md` 做 sha256
  对比，结果写入 `evidence.catalogIntact`；不一致按取证问题报告（20261127 run1~run3
  曾被启动期目录刷新改写，现由启动入口重定向修复）。
- **业务库路径守卫**：seed 与启动入口在导入业务服务前校验库路径属于
  `backend/Evaluation/run_artifacts/`，缺失或指错目录直接终止。

## 浏览器流程语义（判分依据全部来自页面实际输出与会话/草稿接口）

1. **确认卡只认页面**：`[data-unified-confirm-card]` 上存在未禁用的「接受修改」按钮
   才算「生成可操作的修改确认卡」；会话 API 的 `pendingEditPlan` 只记为诊断字段
   `pendingPlanApi`，不作判分依据（按钮没出现就不能读回+点击）。
2. **发送前 + 接受前两次读回**：`GET /api/drafts/{draft_id}` 的业务内容都必须与
   fixture 一致（仅忽略 metadata.revision），且接受前的 revision 与发送前一致，
   作为「确认前草稿保持原样」的对照。接受前读回会把 revision 登记为基线
   （`window.__mgsrRevisionBeforeAccept`）；点击接受后轮询**同一草稿**，等
   revision **大于**基线才算提交成功（`afterAccept.applied`），之后才重开页面取证
   ——与评分器的提交判断（revision 推进 + 业务内容变化）对齐，不锁定组件类型；
   未生成确认卡的业务红灯路径不受影响。
3. **终态按业务结果判**：取起始与重开后 `reportPreviewPayload` 里目标卡片**实际
   返回**的指标，对照三项的标签、顺序与原始数值；实际指标组经
   `component.metrics[].fieldRef` 取数（`simulated_data_service._metric_group_payload`），
   旧 `templateBinding.previewSpec.metrics` 留在草稿里**不作为通过依据**——
   保留标签但换数据（数值与起始预览不一致）、数值变占位符，都判失败；
   METRIC_GROUP 实现额外核对 `component.metrics[].fieldRef` 与载荷 metricKey 一致
   （载荷必须按当前定义取数）。等价绑定以「数值相等 + 当前定义绑定核对一致」为准。
4. **页面几何**：三块 `data-region-metric` 的实际标识、可见文本（须含原数值）、
   `getBoundingClientRect()`：同一 y 带（容差 2px）、横向互不重叠、每块都在原卡片
   边界内且区域在面板可视范围内（溢出裁切判失败）；相邻表格业务内容未变且可见。
   布局实现不锁定（组件类型只记录，不作为判据）。

判分是**确定性 Python 规则**（无模型裁判）；业务链路用既有模型配置跑真实
AgentScope。有参考答案口径：fixture 即金标起点与身份清单；终态允许满足业务
条件的多种实现。

报告分级（`verdict.json` 的 `kind`）：

| kind | 含义 |
| --- | --- |
| `通过` | 全部条件满足，score 1.0 |
| `业务红灯` | 隔离库消息表 / 页面证据确凿的业务失败（如 `EDIT_TRIAL_FAILED`）；浏览器取证缺口在理由里以「取证缺口」如实另列，不与业务结论混淆 |
| `取证问题` | 无权威业务失败证据，但关键取证缺失或浏览器超时，无法下定论 |
| `环境错误` | 服务未就绪 / 起点与原现场不符 / 隔离被破坏 |

trace 采集口径：失败不只看外层 `status`/`businessOk`——外层 `status=ok` 但工具
返回内容里记了异常文本的事件（`UnboundLocalError` / `cannot access local variable`
等，20261127 run1 的 `field_values` 三连即此形态）也会收进 `traceFailures` 并标
`suspicious: "outer-ok-but-exception-in-result"`。

## 评分器自验（先跑这个）

```bash
cd backend
DEEPEVAL_HOME="$PWD/Evaluation/.deepeval" \
DEEPEVAL_CACHE_FOLDER="$PWD/Evaluation/.deepeval/cache" \
DEEPEVAL_DISABLE_LEGACY_KEYFILE=1 \
PYTEST_ADDOPTS="-p no:cacheprovider" \
  Evaluation/.venv/bin/deepeval test run Evaluation/test_metric_group_single_row_judge_selfcheck.py
```

20261127 第三轮结果：**9/9 通过**——
合格正例（原指标/原数值/已提交/重开完整同排）=1 分；
只换第一项数据身份（终态定义/实际预览/浏览器标识同步换，标签数值布局不变）=0 分，理由=指标身份变化；
只交换首尾指标的屏幕 x 坐标=0 分，理由=屏幕顺序变化；
三项同排但最后一项移出卡片右边界=0 分，理由=溢出；
只移除 `finalLayout.regionRect`=取证不完整；
只新增一张无关卡片=0 分，理由=非目标区域发生变化。
回归项：占位符=0 分；浏览器超时+库内权威错误=业务红灯+取证缺口；trace 采集器抓
外层 ok 但返回内容记异常的事件。
20261127 收口轮复验：**9/9 通过**（含收口要求的合格正例 1 分、只换指标身份反例
0 分两例）。注：自验是普通 pytest 断言，deepeval CLI 会追加一句
"No test cases found"（无 DeepEval 指标用例），pytest 层的 9 passed 为准。

## 运行端到端用例

```bash
cd backend
# 首次准备评测 venv（装判分依赖）
python3 -m venv Evaluation/.venv
Evaluation/.venv/bin/pip install -r Evaluation/requirements-eval.txt

DEEPEVAL_HOME="$PWD/Evaluation/.deepeval" \
DEEPEVAL_CACHE_FOLDER="$PWD/Evaluation/.deepeval/cache" \
DEEPEVAL_DISABLE_LEGACY_KEYFILE=1 \
PYTEST_ADDOPTS="-p no:cacheprovider" \
  Evaluation/.venv/bin/deepeval test run Evaluation/test_metric_group_single_row.py
```

隔离写入口径（已用实际运行核对）：会话库/追踪/诊断日志（`AI_DIAGNOSTICS_DIR`
→ 运行目录 `diagnostics/`）/能力目录生成物副本/DeepEval 家目录与缓存/pytest 缓存
（cacheprovider 关闭）全部落在 Evaluation；`backend/` 下不产生 `.deepeval`、
`.pytest_cache` 新写入。`DEEPEVAL_DISABLE_LEGACY_KEYFILE=1` 是必需项——
deepeval 4.3.6 把 `DEEPEVAL_CACHE_FOLDER/.deepeval` 同时用作缓存目录和 legacy
keystore 文件路径，不关掉 legacy 合并会在第二次运行导入时 `IsADirectoryError`。

可选环境变量：`MGS_BACKEND_PYTHON`（业务后端解释器，默认 `/opt/anaconda3/bin/python3`）、
`MGS_ROUND_TIMEOUT_MS`（等确认卡上限，默认 420000，模型候选轮常见 60–104s）、
`MGS_NODE_BIN`（默认 `node`）。本机若配置了失效的系统代理，pip 安装期加
`no_proxy="*"` 并换国内镜像（见 `requirements-eval.txt` 头部注释）。

## 结果解读

- 每次运行的证据落在 `run_artifacts/mgsr_<ts>/`：`evidence.json`（startState /
  startReadback / sent / outcome / draftBeforeAccept / accept / afterAccept /
  finalLayout / serverReadback / db / trace / agent / catalogIntact）、`verdict.json`
  （score、kind、逐条 checks、traceId、EDIT 错误、追踪失败明细、取证缺口）。
- 失败定位：用 `traceId` 在 `edit-trace/edit-trace.jsonl` 里查同 sessionId 的事件；
  页面证据用 `browser/report.json` 的 `flows[].vars`。
- 业务红灯时「真实流程尚未验证接受后的结果」会如实写进理由；业务修复另行授权后，
  用同一条 Eval 和同一套通过条件复跑验绿。

## 实际运行记录

### 20261127 第一轮（修复前：评分器永远验不绿 + 隔离缺陷）

三次端到端（run1/run2 浏览器取证被 CDP 单次 evaluate 30s 硬超时截断，outcome
未落 vars；run3 页面失败证据完整）。三次均为红灯，隔离库与 trace 证据一致：
`EDIT_TRIAL_FAILED`、无确认卡、草稿未变；run1 的 trace 里 `submit_edit_plan`
三次命中 `field_values` UnboundLocalError（外层 `status=ok`，旧采集器漏收，已修）。
当时评分器存在：`neighborVisible` 字段错读、确认卡可被会话 API 提前判有、换绑/
裁切不判失败、业务目录生成文件被启动期刷新改写——均已在本轮修复。

### 20261127 第二轮（修复后）

- **评分器自验：7/7 通过**（合格 1 分、换绑 0 分、裁切 0 分、占位符 0 分、
  缺证据=取证问题、超时+库内错误=业务红灯、trace 采集器抓外层 ok 但返回内容
  含异常的事件）。
- run4（`mgsr_20261127_093220`，已删目录）：启动入口漏 `sys.path` 注入，
  `ModuleNotFoundError: app` → 环境错误；修复并对守卫做了三态单测
  （运行目录内放行 / 业务库路径终止 / 缺环境变量终止）。
- run5（`sess_mgsr_20261127_093427` / `trace_a74b236cd7234aa8`）：**业务红灯，
  非结构化错误形态**——轮次耗尽（模型自述试做连续失败），页面无确认卡、
  草稿未变，库内无 `error.code`；trace 里 `field_values` 异常 5 次全部被新采集器
  抓到（外层 ok + 返回内容记异常，标 `suspicious`）。隔离与 AgentScope 实证通过。
- **run6（`sess_mgsr_20261127_094008` / `trace_5762a5ee515943e8`，最终交付轮）**：
  **业务红灯**，结构化错误形态——返回 `EDIT_TRIAL_FAILED`（「修改计划在预执行
  校验时没有通过，原草稿保持不变」），页面无确认卡（错误气泡已取证），trace 里
  `field_values` UnboundLocalError 6 条（含外层 ok 事件）。发送前/接受前读回均
  revision=1 未变；重开页面仍是原 2+1 布局（62.2/5.0/64.5）。`catalogIntact=true`
  （业务生成文件跑前跑后逐字节一致），`agent.impl=AgentScopeReportAgent`
  （无 Fake），两流程零失败步骤、8 项取证变量齐全。
  verdict：`run_artifacts/mgsr_20261127_094008/verdict.json`。
- 结论：业务仍卡在确认卡之前（试做/预执行链路，`field_values` 等缺陷），**接受
  之后的流程尚未验证**——按约定如实保留红灯；业务修复另行授权后用同一条 Eval
  与同一套通过条件复跑验绿。

### 20261127 收口轮（最终交付形态）

- fixture 用户原话按收口指示固定为「核心巡检指标总览，把这三个放到一行去」
  （`source.userMessageNote` 保留了原换行文本的溯源）。
- 评分器快速检查：合格正例 1 分、只换指标身份反例 0 分（理由=指标身份变化），
  全套 9/9 通过。
- **端到端 run9**（`run_artifacts/mgsr_20261127_101542/`，会话
  `sess_mgsr_20261127_101542`，traceId `trace_facf7f166bd540b6`）：**业务红灯**。
  新原话已发出并落库；页面无确认卡（错误气泡已取证），返回 `EDIT_TRIAL_FAILED`
  「修改计划在预执行校验时没有通过，原草稿保持不变」；trace 里 `field_values`
  UnboundLocalError 9 条；发送前/接受前读回均 revision=1 未变；重开页面仍是原
  2+1 布局。`catalogIntact=true`，`agent.impl=AgentScopeReportAgent`（无 Fake），
  两流程零失败步骤。证据路径：`evidence.json` / `verdict.json` /
  `browser/report.json`（截图 mgsr-01~04）/ `edit-trace/edit-trace.jsonl` /
  `haewu.db`（只读回查）。`diagnostics/` 仅在业务写入诊断记录时出现，本轮失败
  发生在试做层未触发诊断事件，重定向已生效。
- 业务修复落地后，用同一条 Eval、同一套通过条件复跑验绿（预期 score 1.0）。
- 备注：本轮多个运行之间观测到业务目录 `capability_catalog.generated.md` 的
  哈希在**非本会话运行期间**发生变化（疑似并行会话在改同一仓库）；本套资产的
  隔离校验以「单次运行内部跑前/跑后逐字节一致」为准，六次运行均未被本套评测
  改写业务文件。

## 边界

- 原始 `haewu.db`、`~/Library/Logs/haewu-ai-report` 只读；评测读写全部收敛在
  `Evaluation/`。
- fixture 与产物已脱敏：无凭据、无真实业务数值（模拟数据模式），会话/草稿 id
  仅作溯源标记；截图含工作台页面默认登录条，不构成凭据。
- 不预填成功结果、不回放成品预览、不注入修改计划、不 xfail —— 红灯如实保留。
- 避开 `backend/tests/conftest.py` 的 FakeReportAgent 夹具：本目录测试文件不在
  `tests/` 树内，不会加载该夹具。
