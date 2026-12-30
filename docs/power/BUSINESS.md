# 现货研究与对账

安装和启动见[项目首页](../../README.md)。在工作台点 **现货研究与对账**，可以先运行合成示例，再用同样的列名替换成自己的表。直接选文件只将内容交给当前 PowerDesk 服务处理，不把它导入数据库。保密数据请在本机回环地址运行。

## 一次可复现的检查

下列命令适用于仓库根目录、已激活虚拟环境的终端。示例的行情、成本和客户均为合成数据。每次使用独立目录，已有报告默认不会被覆盖。

```bash
s=powerkit/samples/business
out="$(mktemp -d)"
powerkit quant-storage-analyze --file "$s/prices.csv" --input "$s/storage.json" \
  --include-periods --out "$out/storage.xlsx" --json > "$out/storage.json"
powerkit quant-price-backtest --file "$s/prices.csv" --train-days 14 \
  --storage-model ridge_regression --storage-input "$s/storage.json" \
  --include-predictions --out "$out/backtest.xlsx" --json > "$out/backtest.json"
powerkit settle-portfolio --input "$s/portfolio.json" --include-periods \
  --out "$out/portfolio.xlsx" --json > "$out/portfolio.json"
powerkit settle-reconcile --portfolio "$s/portfolio.json" --statement "$s/bills.csv" \
  --out "$out/bills.xlsx" --json
powerkit settle-reconcile --expected "$s/expected.csv" --statement "$s/statement.csv" \
  --out "$out/diff.xlsx" --json
```

| 验证项 | 应看到的结果 |
| --- | --- |
| 储能测算 | 21 天 × 24 点，计划净收益 20,610.55 元。三种策略合计 1,512 行调度明细 |
| 逐日电价回测 | 测试期为 2026-11-15 至 2026-11-21，168 点。四个模型共 672 条预测。指定岭回归回放的计划净收益为 7,366.82 元 |
| 零售组合 | 3 户合计 57 MWh，按户应收 27,185.00 元，组合毛利 −290.00 元，分时费用共 12 行 |
| 客户应收核对 | 三户均已核字段通过。账单没有单价，严格核对会标出 3 项未核全 |
| 科目差异核对 | 7 项中 3 项待核，账单比系统多 345.01 元。最后一条命令返回 3，报告仍会生成 |

网页中的“运行示例”使用合成数据和当前选项。要复现表中收益，储能参数选 **使用示例成本参数**。回测页先选 **岭回归** 同步回放，再选同一组成本参数。手动填写时，留空造价和磨损默认只扣所填的可变运维。改变输入会清空上一次结果。

## 行情文件和本机行情库

同一张行情表只放一个省份、一个来源，交易日必须连续，每日完整且统一为 24 或 96 点。时区按本地交易时刻处理。可接受乱序行，会按交易日和时段排序。缺日、重复点、价格缺失、时间戳与编号矛盾时先修表，工具不会补零。文件支持 CSV、TSV、XLSX 或 JSON 记录数组，JSON 也可用 `{"records": [...]}` 包装。

| 标准字段 | 可用表头或格式 | 含义 |
| --- | --- | --- |
| `trade_date` | 交易日、交割日、日期，YYYY-MM-DD | Excel 日期单元格也可用。有完整时间戳时可省略 |
| `point_id` | 时段、点号、slot | 每天从 1 开始。整点表也接受 1、5、9 到 93 的 15 分钟编号 |
| `time` 或 `timestamp` | 时刻或时间戳，例如 00:15 或 2026-11-01 00:15:00 | 与时段编号可二选一。含 24:00 的完整序列按终点解释。跨日午夜时间戳需给出它所属的交易日 |
| `rt_price` | 实时电价、实时出清价 | 实现价，允许负价。默认元/MWh |
| `da_price` | 日前电价、日前出清价 | 计划电价或预测时已知的外生变量。默认元/MWh |
| `forecast_price` | 预测电价、电价预测值、预测价 | 可选，仅直接读表时使用。选择“自有预测价列”后按该列安排充放电 |
| `baseline_load_mw` | 基线负荷、基线用电负荷 | 可选，非负，单位 MW。计算需量变化时必填 |
| `is_workday` | 是否工作日、工作日标记 | 可选，整日一致的 0 或 1。未给时仅按周一至周五估计 |
| `province`、`source_id` | 省份、数据来源 | 可选，给出时不可留空或混用多个值 |

建议明确给出编号或时刻。两者都没有时按每个交易日的原始行序推断并警告。带单位的价格列如“实时电价（元/kWh）”会乘 1,000，换算记录在 `source.scaled_from_kwh`。同一字段不能同时用两个表头。时间只填本地时刻或带 +08:00 的时间戳，不要混用时段起点与终点。

命令行用 `--header 2` 选择第 2 行表头，`--sheet 行情` 选工作表，`--encoding gb18030` 选文本编码。研究和对账默认读取 UTF-8 文本，XLSX 优先选“标准化底稿”，否则取第一张表。未计算的 Excel 公式或错误单元格需先处理。网页单个文件上限 8 MiB，解析后每次请求的 JSON 上限 12 MiB，超出时可用命令行。直接读表上限 20 MiB、15 万条记录、256 列、800 万个单元格，JSON 文件上限 12 MiB。

需要重复查询时，可显式将行情写入独立的 SQLite 行情库。以下例子用临时目录模拟 SD 来源，数据仍为合成值。

```bash
export POWER_HOME="$(mktemp -d)"
powerkit ds-ingest-csv --province SD --start 2026-11-01 --end 2026-11-21 \
  --file powerkit/samples/business/prices.csv --hourly-mode keep_hourly --source-id demo_local --json
powerkit quant-storage-analyze --province SD --start 2026-11-01 --end 2026-11-21 \
  --source-id demo_local --input powerkit/samples/business/storage.json --json
powerkit quant-price-backtest --province SD --start 2026-11-01 --end 2026-11-21 \
  --source-id demo_local --json
```

`ds-ingest-csv` 沿用原有默认值 `expand_96`，会将每小时价格复制到四个 15 分钟点。要和直接读取小时表一致，请用 `keep_hourly`。库内研究需要完整查询区间，多个来源并存时用 `--source-id` 指定其中一个。直接文件输入与库内查询参数不能混用。网页导出时会核对库内数据版本，发生变化需重新计算。

## 储能口径

- **计划与上限**　固定窗口优先在前段充、后段放。预测调度按预测价排计划，三种策略都按实现价结算。事后上限只针对当前网格、约束和扣磨损运维后的套利目标。需量变化另行计算，最终净收益可能有不同排序。
- **输入方式**　`--file` 读表，`--input` 可配合传入[示例配置](../../powerkit/samples/business/storage.json)。只有实现价时，显式加 `--forecast-col none` 做事后测算。也可仅用 `--input` 提供 `prices`、可选 `forecast_prices` 和 `dt_hours` 数组配置，缺预测时结果标为 `perfect_proxy`。数组模式默认每点 0.25 小时，表格模式按粒度推断。
- **调度边界**　默认功率 1 MW，能量区间 0–2 MWh，步长 0.1 MWh，充放电效率各 0.95。期初和期末须在能量网格上。多日默认 `daily`，每日回到起始能量，指定期末只约束最后一段。单段 `horizon` 使用全段预报，最多 1,440 点。离散步长可能限制可达功率和容量。
- **成本**　若未给 `wear_cost`，单位放电磨损按“单位造价（元/kWh）× 1,000 × 置换比例 ÷ 循环寿命”计算。可变运维 `om_var_cny_per_mwh` 另加。示例合计 105 元/MWh。逐日和逐时段现金流已扣这两项。等效循环按电网侧放电量除以可用容量计算。
- **净收益**　扣磨损和运维后的套利收益，加需量变化收益，减站用电与日历衰减。站用电按固定功率和指定电价计算，缺站用电价时取样本均价。日历衰减按总投资、置换比例和年衰减百分数折算。需量按基线峰值减储能及站用电调整后的峰值，有日期按自然月，否则按连续 30 天。样本不满整期按覆盖时长折算，增峰作为负收益。
- **年化**　整日且期初期末能量相同，才将净收益除以 `1 + vat_rate`，再按 365 天线性外推。静态回收期只在有投资额且年化净额为正时显示。短样本、简化税率、未计融资和辅助服务等假设限制了适用范围。年化值不代表收益承诺。

### 逐日套利与回撤

提供预测价、逐日调度、覆盖整日且首尾能量相同时，`daily_risk` 给出亏损日数、最长连续亏损天数、收益最低日及最大回撤。按每天结束时累计的计划套利收益计算，期初为零，历史最高值减当日累计值即当日回撤。最大回撤以元表示，未统计日内波动。例子中若五天分别赚 20、−50、−30、100、−40 元，累计值最终为零，第 1 天到第 3 天的回撤为 80 元。

每天的固定窗口、计划和事后上限均按实现价结算，扣除磨损和可变运维。亏损和回撤用未舍入值判断，报表金额显示到分。需量变化、站用电与日历衰减另计入全期净收益。实价代入的事后调度、跨日调度和期末能量不闭合的样本不展示逐日风险。

**试一次预测错位。** 在储能测算页选 **自有预测价列** 和 **使用示例成本参数**，勾选 **保留逐时段调度明细**，点击 **运行示例**。合成表的 `forecast_price` 只在 11 月 16、17、20 日将当天的日前价循环后移 3 小时，模拟时段错位。实现价不动。计划净收益为 15,176.86 元，亏损 3 天，11 月 15 日日末到 17 日日末的最大回撤为 1,793.11 元。在“逐日明细”筛选 **亏损日**，点击日期即可查看对应的充放功率、实价与预测值。这组人为偏移只用于检查模型表现和排查时段映射。

```bash
powerkit quant-storage-analyze --file powerkit/samples/business/prices.csv \
  --input powerkit/samples/business/storage.json --forecast-col forecast_price --json
```

## 滚动回测与回放

按交易日向前滚动，每次只预测下一天。默认训练窗口 14 天，最少 7 天，输入至少比窗口多一天。价格滞后特征可取自窗口前的历史，训练目标只取窗口内已发布的观测。岭回归初期缺少 7 日滞后特征时回退到昨日同期，并单列回退日期。

| 模型编号 | 预测方法 |
| --- | --- |
| `lag_1d` | 前一日同时段，默认误差比较基准 |
| `lag_7d` | 上周同时段 |
| `similar_day_weighted` | 工作日属性相同时优先，按远近衰减 |
| `ridge_regression` | 历史价、时段谐波、工作日和可选外生变量，逐折筛选、填补和标准化 |

预测实时价时，默认只把存在的日前价列作为额外外生特征。若在实际预测时刻拿不到日前价，请取消网页中的勾选或在命令行只写 `--exog-cols` 不跟列名。显式追加其他列前，须确认对应版本在当时已发布。程序不能验证自备数据的发布时间。实测气象、负荷和事后标签不应作为事前输入。

岭回归只使用当前训练窗口内有效率至少 80% 的外生列，空值用该窗口均值填补，填错的文本或布尔值会报错。报告列出因数据不足而未采用的天数和预测日填补的点数，接口分别提供实际使用天数 `exog_feature_days` 与填补点数 `exog_imputed_points`。

按测试集 MAE 排名仅用于复盘。MASE 以每折训练期昨日同期误差为尺度，相对 MAE 用测试期基准误差。DM 统计量按天汇总平方损失差，给出正态近似的双侧 p 值，不校正跨日自相关。短样本慎解读。P10、P50、P90 仅用此前样本外残差校准，最多回看训练窗口的天数，默认满 96 个残差点才给区间。覆盖率只统计有区间的点。

`--storage-model` 在计算前固定回放模型，按天回放测试期预测，不会自动挑选事后第一名。默认只返回排名最前模型最后一天的逐点样本，完整明细需 `--include-predictions`。回放参数 JSON 中可加 `"include_periods": true` 保留调度明细。

## 逐项核对和分户检查

先选一种重算来源，再指定外部账单。两侧使用相同的客户编号、交易日、时段和科目编码作为匹配键。同侧重复键直接报出源行。可使用[重算科目](../../powerkit/samples/business/expected.csv)和[中文外部账单](../../powerkit/samples/business/statement.csv)两种表头。JSON 使用数组或 `{"items": [...]}`。

| 字段 | 说明 |
| --- | --- |
| `account_id`、`trade_date`、`slot` | 可选，分别对应户号、交易日和 1–96 的时段。保留前导零的编号请在原表使用文本 |
| `item_code`、`item_name` | 科目编码与可选名称。历史数据仅有数字时段时兼容用其作科目编码 |
| `quantity_mwh`、`price_cny_mwh` | 电量与单价。也接受 `quantity_kwh`、`price_cny_kwh` 或标明相应单位的中文列，会统一为 MWh 和元/MWh |
| `amount_cny` | 金额（元）。缺失时须有完整电量和单价，按两者乘积计算 |

- `--expected` 直接提供重算表，外部账单和重算表可分别指定 `--header`、`--sheet` 和 `--expected-header`、`--expected-sheet`。
- `--run` 使用已保存的教学复盘编号。汇总科目为 `contract_energy`、`da_adjust_energy` 和 `rt_deviation_energy`。加 `--by-slot` 可拆成 72 或 288 项。网页中可从“用本次复盘对账”进入。汇总行没有单一结算单价。
- `--portfolio` 根据组合 JSON 重算各户应收，科目为 `retail_bill`，按户取到分。网页中可在组合结果点 **核对本次应收**，沿用本次输入和规则包，选入[客户账单](../../powerkit/samples/business/bills.csv)后核对。更改组合输入会清除传递的结果。

差额一律为账单减系统，先用原始十进制数判断容差，再格式化到分。默认逐项电量、单价、金额容差分别为 0.001 MWh、0.01 元/MWh 和 0.01 元。等于容差时通过。缺项、超限都会阻断通过。双方可核字段完全一致时记 `matched`，未提供的量价会列在 `unchecked_fields`。加 `--require-details` 要求双方均有完整量价。

`--account-tol` 按客户汇总未舍入净差，要求每行有客户编号。`--total-tol` 核对整单净差。默认不启用这两项。不同客户的正负差可能抵消，建议同时查看分户核对和绝对差额合计。量价齐全时，电量影响等于电量差乘系统单价，单价影响等于单价差乘账单电量，剩余差额单列。符号、千倍单位和量价原因均为排查提示。

如果原表的每一笔电费应等于电量乘单价，可以填写 **量价验算容差** 或加 `--product-tol 0.01`。程序分别验算两边的原始行。例如两张表都把 2 MWh × 300 元/MWh 记成 650 元，跨表差额为零，量价验算仍会在两边各标出 50 元。仅验算原表独立提供量、价、金额的行，不把自动补算的金额计入已验算行数。含税费、分摊或其他调整的合并科目可能不满足这个等式，所以此项默认关闭。

## 零售组合

参照[组合 JSON](../../powerkit/samples/business/portfolio.json)。`wholesale_prices` 为各时段元/MWh，`accounts` 中每户的 `actual_mwh` 和可选 `declared_mwh` 必须与批发价等长，电量非负。缺少申报曲线时按实际量代入并提示，偏差费用需另行核实。

| 套餐 | 计价 |
| --- | --- |
| `fixed_price` | 固定单价 `price_cny_mwh` |
| `tou_fixed` | 根据 `slot_periods` 查 `tou_prices` |
| `spot_passthrough` | 批发价加 `service_fee_cny_mwh` |
| `capped_spread` | 现货联动价限制在 `floor_price_cny_mwh` 和 `cap_price_cny_mwh` 之间 |

代收代付按实际电量乘输配、基金和辅助服务单价之和计算，同时计入收入与成本。线损成本按批发电能量成本乘线损率估算。毛利等于售电电能量收入减批发电能量成本、线损与偏差考核。报告将逐户取到分的应收合计与组合汇总后取到分的差额单列。

规则包 `deviation_basis` 默认 `aggregate`，先合计整期电量再计算绝对偏差。选 `slot` 时逐时段计算绝对偏差和免考核带之外的电量，避免正负偏差抵销。超带电量乘考核单价计费。负毛利、高偏差、缺少申报和限价触发会单列。自定义规则包始终标为 `custom_unverified`，对账一致不代表已核验省级规则。

勾选 **保留逐户分时费用** 或传入 `--include-periods` 后，可点击客户明细或预警中的客户名查分时费用，也可以在 Excel 中逐行复算，最多 15 万行。以一号车间第 3 时段为例，8 MWh 售电收入 3,280 元，减去批发成本 6,000 元、线损 120 元、考核 26 元，毛利为 −2,866 元。分时费用保留未取整值。缺少申报曲线或只按整期计算偏差时，分时考核与扣考核后毛利留空，可查考核前毛利和整户汇总。

## 程序接入与导出

| POST 路径 | 主要 JSON 输入 |
| --- | --- |
| `/api/v1/quant/storage/analyze` | `records` 或 `prices` 数组，或 `province`、`start_date`、`end_date` 与可选 `source_id` |
| `/api/v1/quant/price/backtest` | `records` 或库内查询，来源用 `spot_source_id`。可加 `train_days`、`exog_cols`、`storage_model`、`storage_params` |
| `/api/v1/settle/reconcile` | `statement_items` 与 `expected_items`、`run_id`、`portfolio` 中的一种，可加 `amount_tol`、`product_tol`、`account_tol`、`total_tol`、`require_details` 等 |
| `/api/v1/settle/portfolio` | 与组合输入 JSON 相同，可内嵌 `rule_pack`，用 `include_periods: true` 返回逐户分时费用 |
| `/api/v1/analysis/parse` | `name` 只传文件名，`data` 传文件的 Base64 字符串。可加 `sheet`、`header`、`encoding`。返回 `data`，不接受服务器文件路径 |

四个业务接口在原路径末尾追加 `/export`，提交同一份输入和 `"format": "xlsx"` 即可下载。结算接口还支持 `"format": "md"`。库内行情导出时可把计算结果的 `source.data_version` 作为顶层 `data_version` 传回，数据变更时返回 `SOURCE_CHANGED`。接口按输入重算报告，客户端不能直接提交汇总数字。样例可通过 `GET /api/v1/analysis/examples/prices.csv` 等路径下载。

命令行用 `--out` 选择报告路径，显式加 `--overwrite` 才替换已有输出，不允许覆盖输入文件。对账未通过时，HTTP 仍返回计算成功的报告，程序应检查 `summary.passed`。CLI 对应退出码为 3。文件、参数或数据来源错误会返回结构化错误，CLI 对应退出码为 2。
