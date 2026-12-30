# PowerDesk（`powerkit`）

本地电力数据分析和核对工作台。可以用 24/96 点电价表回测预测模型、回放储能收益，用自有科目表、复盘快照或零售组合核对账单，追溯到客户、交易日、时段和源行。

同一仓库还保留表格清洗、购电成本复盘、日前方案比较、负荷预测、公开资讯与政策检索、出清实验和多节点教学仿真。

[现货研究与对账](docs/power/BUSINESS.md) · [模块边界](docs/power/ARCHITECTURE.md) · [快速数据清洗](docs/power/CLEANER.md) · [上手教程](docs/power/QUICKSTART.md) · [电力交易仿真](docs/power/SIMULATION.md) · [功能与使用边界](docs/power/STATUS.md)

> **适用范围**　内置教学模型和自定义规则包均未经省级官方规则和真实账单核验。分析结果仅供研究与排查，不连接交易账户、不报单。文件测算、对账和仿真可离线使用。启用资讯、政策或气象采集等功能时会访问相应外部服务。

## 快速开始

需要 Python `>= 3.11`。首次使用时创建独立虚拟环境：

```bash
# 在仓库根目录执行
python3 -m venv .venv-power
.venv-power/bin/pip install -e .
source .venv-power/bin/activate
```

### 启动本地 Web 入口

```bash
./start_power.sh
# 或显式指定地址、端口与数据目录
POWER_HOME=~/.powerkit .venv-power/bin/powerkit web --host 127.0.0.1 --port 7861
```

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `POWER_HOME` | `~/.powerkit` | 本地 SQLite 数据目录，含复盘库 `power.sqlite3` 与行情库 `market_data.sqlite3` |
| `POWER_HOST` | `127.0.0.1` | 监听地址（建议保持本机回环地址） |
| `POWER_PORT` | `7861` | 监听端口（被占用时会报错退出，不会终止占用进程） |

> 电力入口不自动读取 `.env` 文件；所有配置均通过显式环境变量或 CLI 参数传入。

### 先跑通现货研究与对账

打开工作台的 **现货研究与对账**，在四个页签任选一个点击 **运行示例**。储能页选择 **使用示例成本参数** 后，21 天合成样本的计划净收益为 20,610.55 元。对账示例故意保留 3 个待核项，账单比系统多 345.01 元。直接选文件分析不会导入数据库。

以下命令在仓库根目录运行，输出到新的临时目录。对账示例的退出码应为 `3`，仍会生成报告。

```bash
s=powerkit/samples/business
out="$(mktemp -d)"
powerkit quant-storage-analyze --file "$s/prices.csv" --input "$s/storage.json" --out "$out/storage.xlsx" --json
powerkit quant-price-backtest --file "$s/prices.csv" --storage-model ridge_regression --storage-input "$s/storage.json" --out "$out/backtest.xlsx" --json
powerkit settle-portfolio --input "$s/portfolio.json" --out "$out/portfolio.xlsx" --json
powerkit settle-reconcile --statement "$s/statement.csv" --expected "$s/expected.csv" --out "$out/diff.xlsx" --json
```

详见[输入表头、单位、回放假设、结果核验与 HTTP 接口](docs/power/BUSINESS.md)。

## 日常操作

### 命令行（`powerkit`）

支持 `--json` 的命令开启该选项后，`stdout` 只输出单行 JSON 对象，诊断信息写到 `stderr`。

| 命令 | 用途 |
| --- | --- |
| `powerkit quant-storage-analyze` | 比较固定窗口、预测调度与事后上限，拆分各项成本，定位亏损日和最大回撤 |
| `powerkit quant-price-backtest` | 四个模型逐日滚动回测，可预先选一个模型做样本外储能回放 |
| `powerkit settle-reconcile` | 按科目逐项核对，支持分户及整单容差、量价验算与差异归因 |
| `powerkit settle-portfolio` | 按户计算零售应收、批发成本和偏差费用，可逐时段追溯毛利 |
| `powerkit demo <样例名> [--json]` | 导入内置样例并执行匹配计算（`broken96` 返回退出码 `3` 且不计算） |
| `powerkit ingest --csv <data.csv> --meta <meta.json> [--json]` | 校验并导入标准 CSV 与元数据 JSON，返回 `dataset_id` |
| `powerkit run --dataset <id> --operation review\|compare\|check [--params <p.json>] [--json]` | 对已导入的有效数据集执行复盘、情景比较或单价金额检查 |
| `powerkit samples` / `powerkit datasets` | 列出内置样例或本地批次 |
| `powerkit dataset ID` / `powerkit issues ID` / `powerkit rows ID` | 按批次号查元数据、问题或明细，后两条可用 `--offset` 和 `--limit` 翻页 |
| `powerkit runs --dataset ID` / `powerkit run-show RUN_ID` | 查看运行列表与完整快照 |
| `powerkit export --run RUN_ID --format xlsx --out review.xlsx` | 导出快照，Markdown 使用 `--format md` |
| `powerkit web [--host H] [--port P]` | 启动本地 HTTP 服务（默认 `http://127.0.0.1:7861`） |

**退出码**　`0` 成功，`1` 内部或存储错误，`2` 文件、参数、元数据或未找到等输入错误，`3` 对账未通过、数据质量阻断、操作不匹配或规则未核验。

快速体验（完整上手教程见 [docs/power/QUICKSTART.md](./docs/power/QUICKSTART.md)）：

```bash
export POWER_HOME="$(mktemp -d)"
.venv-power/bin/powerkit demo review24 --json
.venv-power/bin/powerkit demo plan24 --json
.venv-power/bin/powerkit demo broken96 --json   # 退出码 3，打印重复与缺失错误
```

### Web 端现状

在“历史记录”中点击运行编号可重新打开快照，交易复盘结果页可直接选择“用本次复盘对账”。“现货研究与对账”支持下载 JSON 和 Excel，两类结算结果还能导出 Markdown。多日映射导入使用 CLI，组合汇总、七日负荷预测和规则查询可通过 CLI 或 HTTP 调用。

## P5.1 组合复盘与区间月报

以下示例在独立目录中生成两日汇总。只有 20 日有数据，覆盖率为 0.5，19 日列为缺失，均价按实际用电量加权。

```bash
export POWER_HOME="$(mktemp -d)"
powerkit demo review24 --json > "$POWER_HOME/run.json"
powerkit aggregate --market JS --portfolio-id DEMO_01 --price-point DEMO_POINT \
  --start 2026-12-19 --end 2026-12-20 --out "$POWER_HOME/summary.xlsx" --json
```

日期包含两端。默认每天选最新创建的复盘，也可用 `--run-ids ID1 ID2` 明确指定快照，每天最多一条。粒度或模型混用会被阻断。HTTP 入口为 `POST /api/v1/aggregations/review`。

## P5.2 多日 GridCheck 表格导入

先预览 CSV、TSV 或 XLSX 的前 20 行。文本默认按 UTF-8 严格解码，可加 `--encoding gbk` 或 `--encoding gb18030`。Excel 可用 `--sheet` 指定工作表，默认优先选择“标准化底稿”。

```bash
powerkit inspect-file --file data.xlsx --json
powerkit ingest-table --file data.xlsx --mapping map.json --meta meta.json --json
```

将预览结果的 `suggested_mapping` 对象保存为 `map.json`，核对每列的表头。也可采用下面的完整写法，只有 `columns` 必填。文本文件省略 `sheet`，可在映射文件中设置 `encoding`。表头行号从 1 开始。

```json
{
  "sheet": "标准化底稿",
  "header_row": 1,
  "columns": {
    "delivery_date": "交易日",
    "slot": "时段编号",
    "series_id": "序列",
    "quantity": "换算电量 MWh",
    "price": "价格（所选单位）"
  },
  "start": "2026-10-01",
  "end": "2026-10-31"
}
```

从 [grid96 元数据](powerkit/samples/grid96/meta.json) 复制一份 `meta.json`。将 `kind` 改为 `gridcheck_v2`，保留 `schema_version` 为 1，按实际填写来源、市场、组合和可用时间。用户文件使用 `source_kind` 为 `user_file`。可省略 `delivery_date`，每个交割日取自表格。请显式确认 `quantity_unit` 和 `price_unit`。上例的换算电量须填 `MWh`，价格按“字段口径”填 `CNY/MWh` 或 `CNY/kWh`。原始平均负荷若为 `MW`，每 15 分钟折算一次电量。时刻按 `label` 的 `start` 或 `end` 解释，编号始终为 1–96。

多日文件最多 20 MiB、150,000 条数据，v1 保留 5 MiB、10,000 条限制。缺省按各节点首末日检查，显式范围包含两端，范围外记录会阻止导入。每个有记录的日期生成一个数据集。整日缺失会在批次结果中报 `MISSING_DAY`，退出码为 3，不生成空数据集。结果包含问题总数和前 500 条问题。可从 `datasets` 取有效日期的 `dataset_id` 运行 `powerkit run --dataset ID --operation check --json`。

## P5.3 出清与储能实验

启动工作台后点击“出清与储能实验”，无需导入批次。两个实验仅用于教学，不写入结算记录。

```bash
.venv-power/bin/powerkit learn-clearing --preset base --export-pypsa check.py --json
echo '{"prices":[100,300],"forecast_prices":[300,100]}' > sim.json
.venv-power/bin/powerkit storage-sim --input sim.json --json
```

- `POST /api/v1/lab/clearing` 接受 `{"preset":"base"}`，可选 `open`、`negative`、`shortage`。可覆盖 `load_a`、`load_b`、`wind_cap`、`line_cap`（MW）与 `wind_bid`、`gas_bid`（元/MWh）。正潮流从 A 到 B。独立复算脚本需要 PyPSA 和 HiGHS，拐点处对偶价可能与右侧增量价不同。
- `POST /api/v1/lab/storage` 接受与 sim.json 相同的对象。实现价 `prices` 必填，预测价 `forecast_prices` 省略时全为零。固定窗口在最前和最后各三分之一时段内尽量充电和放电，窗口长度向下取整且至少一段。三策略均按实现价评价，事后上限仅适用于同一离散网格。
- 默认 `power_mw=1`、`energy_min_mwh=0`、`energy_max_mwh=1`、`initial_mwh=0`、`energy_step_mwh=0.1`、`dt_hours=1`、`eta_c=eta_d=1`、`wear_cost=0`（元/放电 MWh）。默认回到初始能量。可用 `terminal_mwh` 试验其他终态，不可达时返回 `INFEASIBLE_STORAGE`。网格从能量下限开始，最多 1440 段，时段与状态数乘积上限 50 万，单策略转移估算上限 300 万。
- 页内六小时示例采用无储能时的边际报价序列，检验充放方向。价格外生给定，未做发电与储能联合优化。

## P5.4 七日负荷预测与滚动回测

从已导入的有效 `review_v1` 批次读取实际负荷，按市场、组合、结算点和粒度隔离。以下命令共用同一组参数，时间须带时区。

```bash
scope=(--market JS --portfolio-id DEMO_01 --price-point DEMO_POINT --interval-min 60)
.venv-power/bin/powerkit forecast "${scope[@]}" --delivery-date 2026-12-08 \
  --cutoff 2026-12-07T18:00:00+08:00 --method mean --json
.venv-power/bin/powerkit backtest "${scope[@]}" --start 2026-12-08 --end 2026-12-09 \
  --cutoff 2026-12-07T18:00:00+08:00 --evaluation-at 2026-12-10T18:00:00+08:00 --json
```

- `cutoff` 必须早于首个交付日上海零点。回测按日推进截止时间。每次取目标日前最近七个有效日，每日选 `available_at <= cutoff` 的最新版本，发布时间相同时取后导入者。批次来源见 `sources`。
- 默认逐时段取均值，`--method median` 改用中位数。`--same-day-type` 只区分周一至周五和周末。历史不足七天时返回 `insufficient_history` 和空时段列表，单个内置样例也会触发此状态。
- `evaluation_at` 固定事后评分所用实际值的版本，缺实际值标为 `missing_actual`。覆盖率为可评分天数除以区间总天数。MAE 和 WAPE 只统计可评分时段，WAPE 为比率，实际电量全零时为 `null`。
- `cost_impact_cny` 为用预测替代日前电量后的购电成本减原成本，按时段累加 `(q_forecast - q_da) × (p_da - p_rt)`，负数表示少花。无可评分日时误差和成本影响均为 `null`。

HTTP 使用 `POST /api/v1/forecast`、`POST /api/v1/backtest` 和 `POST /api/v1/rules/resolve`。JSON 字段名将命令行选项中的连字符换为下划线，省略 `--json`，粒度为整数，`same_day_type` 为布尔值。

江苏插件处于 `experimental`，尚无核验条款与脱敏账单。下列适用性检查应返回 `RULE_UNVERIFIED`（CLI 退出码 3，HTTP 409）。仅加载本地已核验规则，按交付日匹配左闭右开有效期。

```bash
.venv-power/bin/powerkit rule-check --market JS --participant-role 售电公司 --product 电能量 \
  --point-type 统一结算点 --granularity 60 --delivery-date 2026-12-08 --json
```

## P5.5 本地公告、告警、复盘解释与只读 MCP

普通存储首次打开旧库时先生成同目录备份 `power.sqlite3.bak-v1-<UTC时间戳>`，再以事务增建 `notices` 和 `alerts`，原四表保持不变。数据库版本升至 2，导入元数据的 `schema_version` 仍为 1。回退时停服并保留整个当前目录，将备份复制到新的空目录并命名为 `power.sqlite3`，将旧版程序的 `POWER_HOME` 指向该目录。备份仅包含迁移前的数据。

以下 Python 接口按需调用，告警只保存本地预览，无定时任务或外部推送。

```python
import asyncio
from datetime import datetime
from powerkit.alerts import check_missing, check_threshold
from powerkit.explain import explain_review
from powerkit.notices import import_notice
from powerkit.service import PowerService

service = PowerService()
db = service.storage
run = service.demo_sample("review24")
print(asyncio.run(explain_review(run)))
print(check_threshold(db, run["run_id"], "spread_effect_above", "199"))
print(check_missing(db, market="JS", portfolio_id="DEMO_01",
                    delivery_date="2026-12-20",
                    cutoff=datetime.fromisoformat("2026-12-21T10:00:00+08:00")))
# 准备好本地文件后调用 import_notice(db, "notice.md")
```

- 公告接受 UTF-8 JSON 对象或 Markdown。必填字符串为 `source`、`market`、`doc_number`、`title`、`published_at`。可选字段为 `effective_from`、`source_url`、`summary`、`content`。Markdown 以两行 `---` 包围逐行的 `字段名: 值`，其后正文作为 `content`。按规范化字段计算摘要，同来源同文号的新版关联上一次导入的版本。表中保留摘要文本，缺省时用正文填充，原件请另存。
- `spread_effect_above` 比较日价差效应（元），`rt_deviation_mwh_abs_above` 比较日实时净偏差绝对值（MWh），严格大于才触发。`data_missing_after_cutoff` 在截止后检查指定市场、组合、交付日和类别是否缺有效批次。默认冷却一小时，传入 `cooldown=timedelta(...)` 可调整。未触发或冷却中返回 `None`。
- `explain_review` 默认使用模板。可传入异步本地函数 `complete(api_key, messages)` 和显式 `api_key`。消息仅含固定指令、四个汇总指标和重点时段证据编号。公告正文不进提示词。数字、引用校验失败或模型不可用时，查看 `fallback_reason`。校验不保证自然语言归因正确。

只读 MCP 直接打开已有 v1、v2 或 v3 库，不建库或迁移。可选安装后，按需选择一种传输方式。

```bash
.venv-power/bin/pip install -e '.[mcp]'
.venv-power/bin/powerkit mcp
# 或仅在本机 http://127.0.0.1:8000/mcp 提供服务
.venv-power/bin/powerkit mcp --transport streamable-http
```

若客户端启动子进程，请在客户端的 `env` 中显式设置 `POWER_HOME` 为已有数据库所在目录的绝对路径。遇到 `unable to open database file` 时，先确认该目录下已有 `power.sqlite3` 且可读。

先用 `power_list_datasets` 按交付日等条件筛选，再用 `power_list_runs` 获取批次的运行编号。按编号调用 `power_get_run_summary`、`power_explain_slot`（复盘）或 `power_compare_scenarios`（方案比较）。日期精确匹配，不跨日回退。

## P6 电力交易仿真

启动工作台后点击导航栏 **“电力交易仿真”** 即可进入训练首页，无需导入 CSV 批次。内置场景 `monthly_2026_01`（v2.0，2026-01，31 天）支持可选 **1–5 个电网节点**（默认 2 节点）并以**发电企业**（`power`）或**售电企业**（`seller`）角色参训，基于 **96 个 15 分钟时段**与**峰/平/谷**划分按顺序解锁月度集中竞价（每资产每时段最多 3 段）、月度滚动撮合（连续盘口与确定性 `tick` 行情推进）与日前多节点最小费用流现货出清，提供独立结果页、已完成场次只读历史、草稿自动保存以及完整 16 科目与月/日/96 时段三层结算报告。所有对手盘均为本地确定性合成数据，仅用于教学仿真，非真实交易或结算依据。完整规则、公式与接口表见 [docs/power/SIMULATION.md](./docs/power/SIMULATION.md)。

```bash
export POWER_HOME="$(mktemp -d)"
# 一键运行三阶段完整演示（发电企业 / 售电企业，可选 --nodes 1..5，默认 2 节点）
.venv-power/bin/powerkit sim-demo --role power --json
.venv-power/bin/powerkit sim-demo --role seller --json
.venv-power/bin/powerkit sim-demo --role power --nodes 5 --json

# 手动创建多节点场次并查看场次列表
.venv-power/bin/powerkit sim-start --scenario monthly_2026_01 --role power --nodes 3 --json
.venv-power/bin/powerkit sim-sessions --json
```

- **标准演示结算真值（默认 2 节点）**：发电企业（`--role power`）累计净合约 `18,200` MWh / `5,522,000.00` 元，全月实际发电 `82,863` MWh，总收入 `18,613,834.97` 元，总成本 `9,091,539.91` 元（燃料 `4,514,389.91` + 环保 `2,791,550.00` + 空载 `1,785,600.00`），月度净利润 `9,522,295.06` 元（度电利润 `114.92` 元/MWh）；售电企业（`--role seller`）累计净合约 `3,050` MWh / `994,000.00` 元，全月实际用电 `9,300` MWh，总收入 `4,371,000.00` 元（零售 `3,906,000.00` + 输配代收 `465,000.00`），总成本 `3,421,291.67` 元（含输配代付 `465,000.00`），月度净利润 `949,708.33` 元（度电利润 `102.12` 元/MWh）。
- **存储升级**：仿真场次持久化于 `power.sqlite3` 的 `sim_sessions` 表（SQLite `user_version` 为 `3`，`node_count` 等新状态保存在 `state_json` 中）；首次打开旧 v1 或 v2 库会先自动生成 `power.sqlite3.bak-v1-<UTC时间戳>` 或 `power.sqlite3.bak-v2-<UTC时间戳>` 备份。

## 内置教学样例

详见 [powerkit/samples/README.md](./powerkit/samples/README.md)，所有样例均为交付日 `2026-12-20` 的合成数据：

| 样例 | 粒度 | 用途 | 预期结果 |
| --- | --- | --- | --- |
| `review24` | 60 min（24 点） | 交易复盘 | 总成本 `85,400.00` 元，参考 `85,200.00` 元，价差效应 `+200.00` 元 |
| `review96` | 15 min（96 点） | 交易复盘 | 日汇总与 `review24` 一致；第 73–76 点各 `+50` 元 |
| `plan24` | 60 min（24 点） | 事前 A/B 比较 | `base` 下 B−A `−200.00` 元，`low_rt` 下 `+200.00` 元 |
| `broken96` | 15 min（96 点） | 错误定位 | 重复第 18 时段（源行 19/97）、缺第 35 时段，阻断计算 |
| `grid96` | 15 min（96 点） | GridCheck 单价金额检查 | `2,400` MWh、`720,000.00` 元（无合约信息） |

## 测试

```bash
.venv-power/bin/python -m unittest discover -s tests -p 'test_power_*.py' -v
.venv-power/bin/pip check
```

## 完整文档导航

| 文档 | 内容 |
| --- | --- |
| [现货研究与对账](docs/power/BUSINESS.md) | 四个业务流程、样例结果、口径、文件格式和接口 |
| [模块边界](docs/power/ARCHITECTURE.md) | 仓库内四个子包的职责、依赖和回归验证 |
| [验收记录](docs/power/ACCEPTANCE.md) | 固定样例、各阶段验证、报告下载与仓库外安装 |
| [docs/power/QUICKSTART.md](./docs/power/QUICKSTART.md) | 零基础上手教程、自备数据导入示例、常见错误排查与备份回退 |
| [docs/power/SIMULATION.md](./docs/power/SIMULATION.md) | P6 电力交易教学仿真 v2（1–5 节点、96 点峰平谷、三阶段出清与三层结算报表、20 个 HTTP 路由与 17 个 CLI 命令） |
| [docs/power/DATA_DICTIONARY.md](./docs/power/DATA_DICTIONARY.md) | 全部常量、枚举、`DatasetMeta` 18 字段、CSV 表头、问题码、错误码映射、SQLite v3 表结构与快照 JSON 结构 |
| [docs/power/MODELS.md](./docs/power/MODELS.md) | 结算复盘/事前比较/GridCheck/P5 全部数学公式、7 个单时段手算真值表与 5 组全天样例核对表 |
| [docs/power/STATUS.md](./docs/power/STATUS.md) | 功能入口、版本兼容性与使用限制 |
| [docs/power/DATASOURCE_SPEC.md](./docs/power/DATASOURCE_SPEC.md) | 标准化数据源接口开发文档（v1.0 原文归档） |
| [powerkit/samples/README.md](./powerkit/samples/README.md) | 内置 5 组合成样例构造说明 |

## 标准化数据源接口（`powerkit.datasource`）

面向中国电力市场（以广东、山东、山西等现货省份为核心）的标准化数据采集、清洗、对齐与审计存储管线，详情见 [docs/power/DATASOURCE_SPEC.md](./docs/power/DATASOURCE_SPEC.md)。数据源默认写入独立数据库 `$POWER_HOME/market_data.sqlite3`（惰性初始化），与教学库 `power.sqlite3` 完全隔离。

- **适配器族**：`LocalCSVAdapter` / `ZhidianDCAdapter` / `OpenMeteoAdapter` / `ManualImportAdapter` / `WebScraperAdapter` / `TradingCalendarAdapter` / `CoalBenchmarkAdapter` / `RestAPIAdapter` / `PowerNewsCrawlerAdapter`（Token 仅通过显式参数或 `POWER_API_TOKEN` 环境变量传入，不自动读取 `.env`）。
- **核心表结构**：`market_spot_prices`、`market_tou_tariffs`、`weather_boundary_features`、`task_ledger`、`market_calendar`、`macro_fuel_benchmarks`、`market_news`（数据源库 `user_version = 2`，旧 v1 库首次打开自动生成 `.bak-v1-*` 备份后升级）。
- **特征工程与策略桥接**：`build_feature_wide_table`、`to_storage_sim_payload`（对接 `storage_dispatch.simulate_storage`）、`export_pyomo_arbitrage_script`、`evaluate_price_forecast`（MAE / RMSE / sMAPE / MASE / DM 检验）、`sync_news_to_notices`（按需将政策/公告同步至教学库 `notices` 表，遇反爬/WAF 自动熔断不绕过）。

```bash
powerkit ds-ingest-csv --province SD --start 2026-12-20 --end 2026-12-20 --file powerkit/samples/datasource/sd_spot_96.csv --json
powerkit ds-ingest-csv --province SD --start 2026-12-01 --end 2026-12-31 --file powerkit/samples/datasource/zhidian_tou_sample.csv --dataset-type tou --json
powerkit ds-fetch-weather --province SD --start 2026-12-20 --end 2026-12-20 --station-tag SD_PV_BASE --raw-json powerkit/samples/datasource/open_meteo_sd_sample.json --json
powerkit ds-sync-calendar --start 2026-12-01 --end 2026-12-31 --json
powerkit ds-features --province SD --start 2026-12-20 --end 2026-12-20 --station-tag SD_PV_BASE --out features.csv --json
powerkit ds-crawl-news --list-presets --json
powerkit ds-crawl-news --raw-file powerkit/samples/datasource/power_news_sample.html --source-id offline_demo --sync-notices --json
powerkit ds-news --province JS --include-national --limit 20 --json
powerkit ds-ledger --json
```

### 每日自动采集市场资讯

在使用 systemd 的 Linux 主机上，从仓库根目录运行 `./scripts/install-news-timer.sh`。安装脚本使用本项目的 `.venv-power`，记录安装时的 `POWER_HOME`（默认 `~/.powerkit`）。移动仓库或更换数据目录后请重新安装。

每天北京时间 08:00 采集全部内置源的列表首页，对支持静态正文的来源各尝试前 5 条。任务独立于 Web 工作台运行，错过的定时任务在用户定时器恢复后补跑一次。运行时需能访问仓库所在磁盘和网络。定时采集仅写入数据源库，不自动同步教学公告。每个来源单独记录状态，部分失败或空结果会让服务返回非零退出码。

```bash
systemctl --user list-timers --all powerkit-news.timer
systemctl --user start powerkit-news.service
journalctl --user -u powerkit-news.service -n 20
systemctl --user disable --now powerkit-news.timer
```

以上命令依次用于查看计划、立即采集、查看日志和停用计划。工作台及 CLI 查询默认展示去重结果，可用 `powerkit ds-news --source-id bjx_policy --json` 单独查看指定来源。

### Meta Muse 资讯简报（可选）

每日任务在采集后通过 [Meta Muse Linux Gadget SDK](https://github.com/facebookincubator/muse-gadget-sdk/tree/main/linux#hack-and-extend-it) 的 `musegadget send-user-msg` 提交一条消息。无需 Windows 或公网入站端口。SDK 需要在本机单独安装并用手机配对。配对会授予 Muse 在设备上执行命令和访问文件的能力，建议使用隔离的低权限账户。执行采集的用户需能访问 SDK 的本地套接字，且服务的 PATH 中需有 `musegadget`。

本地预览只显示最近 5 条，不发消息，也不标记为已推送。

```bash
.venv-power/bin/python -m powerkit.datasource.news_push
```

配对完成后，在 `$POWER_HOME/muse.json`（默认 `~/.powerkit/muse.json`）配置 `{"enabled":true}` 使用主聊天。如需单独的会话，增加 `session_id` 字段，值为固定 UUID。不要把 SDK token 写进此文件。删除文件或设为 `{"enabled":false}` 可停用推送，不影响采集。

每个会话首次运行以采集前的已有记录为基线。对最近 5,000 条去重结果判断新增，无新增则静默。有新增时发送总数及最新 5 条的日期、标题、类别和链接，其余条目可在工作台查看。命令成功后整批标记已处理，状态存入同目录的 `news_push.sqlite3`。失败时下次每日任务重试，超时后可能重复送达。命令成功仅表示 SDK 接受消息，手机提醒还取决于 Muse 的回复与系统通知设置。

### 资讯图文解读

打开「市场资讯与公告」，选择一条资讯，在右侧查看图卡。点击图片可放大，点击「下载 PNG」可保存。图卡由本地接口 `GET /api/v1/news/{news_id}/card.png` 按需生成，不访问原文网站。

图卡从标题、摘要或正文摘取最多两组带单位的数字，并保留附近文字。只有标题时会明确标注。阅读路径与提示按标题关键词匹配，属于通用阅读指引，不是对特定事件的价格预测。原文可能包含不同统计口径，请通过详情中的原文链接核实。

渲染依赖 Pillow 和中文字体（Linux 推荐安装 fonts-noto-cjk）。启用 Muse 后，每批最新五条中优先选取一条有正文的资讯作为配图。缺少字体、渲染失败或附件超过 2 MiB 时使用文字简报。Muse 接收图片作为对话输入，手机端是否展示原图由客户端决定。

### 电力政策知识库

从 PowerDesk 首页或顶部导航打开「电力政策知识库」。选择「官方监管与部委」可单独查国家部委与全国 18 个派出能源监管机构的公开网页，选择「电力交易中心（导入）」可查市场主体从各省电力交易中心导出的原始文件，选择「资讯与公告」可查本地资讯库的政策和公告。查询支持空格分词、文号、年份、地区、交易中心与部分自然语言问法，例如「2025年以来虚拟电厂相关政策」或「湖北电力交易中心辅助服务」。年份统计按网页发布日期计算，地区根据标题及跨省区域市场范围推断。官方网页也可能是行业报告或转载，不能直接认定文件仍然有效。

点击年份缩小范围，点击结果查看收录正文、PDF 页码、来源与施行或废止线索。先设定对比基准，再选第二篇有正文的文件并点击「与基准对比」。比较按文本行进行，每份最多取前 12 万字符和 3000 行，最多显示 500 行差异。同一链接或同一交易中心同标题内容变化时留存快照，默认只显示最近收录版本。关联文件依靠标题中的书名号和正文引用匹配，不等于正式替代关系。

全国 35 家电力交易中心（覆盖 31 省及北京/广州两家全国与区域交易中心）的公开门户多为需登录 SPA、HTTP 412 前置校验或专网受限，本工具不绕过任何访问控制。公开直连采集严格标注发布来源为实际能源监管机构，不把监管机构当成交易中心；对需登录才能下载的交易中心文件，支持通过工作台或 CLI 导入 `.pdf`、`.docx`、`.html`/`.htm`、`.txt`/`.md`、`.json`。

```bash
.venv-power/bin/python -m powerkit.policy sources
.venv-power/bin/python -m powerkit.policy search '2025年以来虚拟电厂相关政策' --kind gov
.venv-power/bin/python -m powerkit.policy search '发改办能源〔2026〕814号'
.venv-power/bin/python -m powerkit.policy collect --source regional --pages 2
.venv-power/bin/python -m powerkit.policy collect --source SD --pages 2
.venv-power/bin/python -m powerkit.policy import --exchange gd_px --file 广东现货规则.pdf
```

使用 `detail 文件ID` 或 `compare 基准ID 当前ID` 查看详情与差异。`collect` 的 `--source` 支持 `all`、`regional`、`ndrc`、18 个派出机构编码（如 `sdb`、`nfj`）、具体栏目名或 31 省编码/名称，`--start-page` 指定起始页，默认跳过已收录且无附件失败的链接，`--refresh` 可重新检查。每日资讯任务还会增量刷新全部 38 个官方栏目（国家发改委「通知」+ 18 个区域及省级能源监管机构公开栏目）的首页。标题关键词筛选会有遗漏。独立库位于 `$POWER_HOME/policy.sqlite3`（公开抓取入 `documents` 表，本地导入交易中心文件入 `exchange_documents` 表）。文本型 PDF 使用 Poppler 的 `pdftotext`，每篇最多处理 5 个同白名单站点附件，每个最多 16 MiB、前 300 页和 50 万字符。扫描件未做 OCR。附件或正文变动可能形成新快照，请以正式原文为准。

Muse 通过 `powerkit.policy` 查询独立的官方文件只读副本，**仅复制 `documents` 表中的公开官方文件**，不包含本地导入的交易中心文件（`exchange_documents`）、本地资讯、个人文件和教学数据。返回最多 8 条摘要与原文链接。部署时使用独立账户，将 `scripts/policy-muse.py` 安装至 `/usr/local/lib/powerkit-policy.py`，将 `scripts/powerkit.policy.json` 放在 `/etc/musegadget/commands.d/` 并重启 Gadget。让采集账户拥有目录 `/var/lib/powerkit-policy`，属组为 Gadget 隔离账户组，目录权限 2750。将该目录绝对路径写入 `$POWER_HOME/muse-policy-export`，下次采集后自动更新副本。
