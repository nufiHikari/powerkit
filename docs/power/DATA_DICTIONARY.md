# PowerDesk（`powerkit`）数据字典

本字典覆盖标准 CSV、GridCheck 多日映射、运行快照、电力交易仿真场次和本地存储。导入元数据与健康接口使用版本 1，数据库独立使用版本 3。

---

## 1. 全局常量、枚举与输入上限

| 常量名 | 当前值 | 所在文件 |
| --- | --- | --- |
| `PRODUCT_NAME` | `"PowerDesk"` | `powerkit/__init__.py` |
| `__version__` | `"0.1.0"` | `powerkit/__init__.py` |
| `CURRENT_SCHEMA_VERSION` | `3` | `powerkit/storage.py` |
| `SCHEMA_VERSION` | `1` | `powerkit/models.py` |
| `PARSER_VERSION` | `"powerkit-1.0.0"` | `powerkit/models.py` |
| `ENGINE_VERSION` | `"1.0.0"` | `powerkit/models.py` |
| `DEFAULT_HOST` / `DEFAULT_PORT` | `"127.0.0.1"` / `7861` | `powerkit/settings.py` |
| `MAX_CSV_BYTES` | `5,242,880`（5 MiB） | `powerkit/settings.py` |
| `MAX_JSON_BYTES` | `12,582,912`（12 MiB） | `powerkit/settings.py` |
| `MAX_RECORDS` | `10,000` 条数据记录 | `powerkit/settings.py` |
| `DEFAULT_PAGE_SIZE` / `MAX_PAGE_SIZE` | `100` / `500` | `powerkit/settings.py` |
| `UNVERIFIED_NOTICE` | `"教学测算，未核验省级结算"` | `powerkit/models.py` |

| 枚举常量 | 允许取值 | 说明 |
| --- | --- | --- |
| `MARKETS` | `"JS"`, `"ZJ"`, `"SH"`, `"GD"` | 业务市场标识（江苏/浙江/上海/广东；教学默认 `JS` 不代表绑定江苏规则） |
| `KINDS` | `"review_v1"`, `"plan_v1"`, `"gridcheck_v1"`, `"gridcheck_v2"` | 数据集用途类型，一份数据集只表达一种用途 |
| `SOURCE_KINDS` | `"synthetic"`, `"user_file"`, `"public_file"` | 数据来源类别，导入时保留原始类别 |
| `LABELS` | `"index"`, `"start"`, `"end"` | 时段标签模式（编号 / 左端点 / 右端点） |
| `QUANTITY_UNITS` | `"MWh"`, `"kWh"`, `"MW"`, `"kW"` | 输入电量/平均功率单位（内部统一为 `MWh`） |
| `PRICE_UNITS` | `"CNY/MWh"`, `"CNY/kWh"` | 输入电价单位（内部统一为 `CNY/MWh`） |
| `OPERATIONS` | `"review"`, `"compare"`, `"check"` | 允许的计算操作 |
| `MODEL_IDS` | `"same_point_demo_v1"`, `"energy_check_v1"` | 已注册模型 ID |
| `SEVERITIES` | `"error"`, `"warning"`, `"info"` | 问题级别（仅 `error` 阻断计算） |

**用途—模型—操作强绑定关系：**

| `kind` | 唯一允许的 `model_id` | 唯一允许的 `operation` | `price_point` 约定 |
| --- | --- | --- | --- |
| `review_v1` | `same_point_demo_v1` | `review` | 用户自定义结算点（作为 `series_id`） |
| `plan_v1` | `same_point_demo_v1` | `compare` | 用户自定义结算点（作为 `series_id`） |
| `gridcheck_v2` | `energy_check_v1` | `check` | 固定 `"by_node"`，映射后按交割日拆分 |
| `gridcheck_v1` | `energy_check_v1` | `check` | 固定 `"by_node"`（按 CSV 的`节点`列分 `series_id`） |

---

## 2. 元数据契约（`DatasetMeta`，共 18 个字段）

导入时**严禁缺少必填项、严禁出现未声明的多余字段**（包括拼错字段名），否则抛 `INVALID_META`。

| 字段名 | 类型 | 必填性 | 校验约束与业务语义 |
| --- | --- | --- | --- |
| `schema_version` | `int` | 必填 | 必须为 `1`（拒绝布尔值） |
| `kind` | `str` | 必填 | `review_v1` / `plan_v1` / `gridcheck_v1` / `gridcheck_v2` |
| `source_kind` | `str` | 必填 | `synthetic` / `user_file` / `public_file` |
| `source_label` | `str` | 必填 | 非空来源说明，不含控制字符 |
| `market` | `str` | 必填 | 属于 `MARKETS` |
| `portfolio_id` | `str` | 必填 | 脱敏组合代号，正则 `^[\w\-]{1,64}$` |
| `price_point` | `str` | 必填 | 结算点代号；两个 GridCheck 版本均须为 `"by_node"` |
| `delivery_date` | `str` | v2 映射输入可省略，入库必填 | `YYYY-MM-DD` 有效公历日期（周末/节假日照常保留） |
| `timezone` | `str` | 必填 | 仅接受 `"Asia/Shanghai"` |
| `interval_min` | `int` | 必填 | 仅接受 `60`（24 点）或 `15`（96 点） |
| `label` | `str` | 必填 | `index` / `start` / `end` |
| `quantity_unit` | `str` | 必填 | `MWh` / `kWh` / `MW` / `kW` |
| `price_unit` | `str` | 必填 | `CNY/MWh` / `CNY/kWh` |
| `model_id` | `str` | 必填 | 必须与 `kind` 严格匹配（见上表） |
| `available_at` | `str` | 必填 | 含时区偏移的 ISO-8601 时间戳（如 `2026-12-21T09:00:00+08:00`），表示所有字段中最晚的可得时点 |
| `as_of` | `str \| null` | `plan_v1` 必填 | 决策截止时点（含时区）。**硬约束**：`available_at <= as_of < delivery_date 00:00:00+08:00`；违者报 `LOOKAHEAD` |
| `source_url` | `str \| null` | `public_file` 必填 | 公开资料链接（列表中不泄露） |
| `source_version` | `str \| null` | `public_file` 必填 | 公开资料或数据源版本号 |

---

## 3. CSV 表头与内部规范化字典

CSV 须为 UTF-8（允许单个前置 BOM `\ufeff`）逗号分隔文本，第 1 行为精确表头（严格顺序与列名，拒收重复列与未声明列，如 `plan_v1` 中混入 `q_actual`/`p_rt` 直接拒绝 `INVALID_CSV`）。行尾统一归一为 `\n` 后计算 `source_digest`。

### 3.1 `review_v1`（7 列）

| CSV 列名 | 分组 | 规范化单位 | 说明 |
| --- | --- | --- | --- |
| `slot` | 时段 | 整数 `1..N` | 经 `timegrid` 解析后的规范时段编号 |
| `q_contract` | 电量 | `MWh` | 合约电量（非负） |
| `p_contract` | 电价 | `CNY/MWh` | 合约电价（允许零与负数） |
| `q_da` | 电量 | `MWh` | 日前总电量（非负） |
| `p_da` | 电价 | `CNY/MWh` | 日前电价（允许零与负数） |
| `q_actual` | 电量 | `MWh` | 实际用电量（非负） |
| `p_rt` | 电价 | `CNY/MWh` | 实时电价（允许零与负数） |

### 3.2 `plan_v1`（8 列）

| CSV 列名 | 分组 | 规范化单位 | 说明 |
| --- | --- | --- | --- |
| `slot` | 时段 | 整数 `1..N` | 经 `timegrid` 解析后的规范时段编号 |
| `q_contract` | 电量 | `MWh` | 已知合约电量（非负） |
| `p_contract` | 电价 | `CNY/MWh` | 已知合约电价（允许零与负数） |
| `q_forecast` | 电量 | `MWh` | 决策时负荷预测总量（非负） |
| `q_da_a` | 电量 | `MWh` | 备选方案 A 的日前申报总量（假设按计划成交） |
| `q_da_b` | 电量 | `MWh` | 备选方案 B 的日前申报总量（假设按计划成交） |
| `p_da_est` | 电价 | `CNY/MWh` | 预估日前价格（允许零与负数） |
| `p_rt_est` | 电价 | `CNY/MWh` | 预估实时价格（允许零与负数） |

### 3.3 `gridcheck_v1`（5 列中文表头）

| CSV 列名 | 规范化键 | 单位 | 说明 |
| --- | --- | --- | --- |
| `交易日期` | `delivery_date` | `YYYY-MM-DD` | 必须与元数据 `delivery_date` 一致，否则报 `MIXED_SCOPE` |
| `时段` | `slot` | 整数 `1..N` | v1 固定 `15` min + `end`，输入 00:15 至 24:00 |
| `节点` | `node`（并作 `series_id`） | 文本 | 不同节点的相同时段互不去重 |
| `平均负荷` | `avg_load_mw` / `energy_mwh` | `MW` / `MWh` | 按 `quantity_unit` 规范化并同时存功率与电量 |
| `结算价格` | `price` | `CNY/MWh` | 按 `price_unit` 规范化 |

### 3.4 `gridcheck_v2`（多日映射）

用 `inspect-file` 预览和 `ingest-table` 导入 CSV、TSV 或 XLSX。标准 `ingest` 不接受 v2。映射对象的 `columns` 将 `delivery_date`、`slot`、`series_id`、`quantity`、`price` 对应到源表头。可选 `header_row`（从 1 起）、`sheet`、`encoding`、`start` 和 `end`。详见 [README](../../README.md)。

- 文件最多 20 MiB、150,000 条数据。每个有记录的日期生成独立批次，每节点每天 96 个 15 分钟时段。编号 1–96，时刻按起点或终点解析。
- 单位取自元数据，电量不重复乘以时长。未计算的公式和错误单元格需回到原表修复。
- 批次级 `MISSING_DAY` 表示某节点整日缺失，退出码 3。返回问题总数和前 500 条，不创建空日数据集。已入库的有效日可独立执行 `check`。

---

## 4. 时间网格与单位换算规则（`powerkit/timegrid.py`）

- **时段数**：`N = 1440 / interval_min`；`60 min → N = 24`，`15 min → N = 96`。左闭右开区间，第 19 小时为 `18:00–19:00`，第 96 个 15 分钟时段为 `23:45–24:00`。
- **标签解析**：
  - `label = "index"`：仅接受纯数字整数 `1..N`（如 `"19"`）。
  - `label = "start"`：对齐的 `HH:MM`，允许 `"00:00"`（slot 1），**拒绝 `"24:00"`**。
  - `label = "end"`：对齐的 `HH:MM`，允许 `"24:00"`（归属当日 slot `N`），**拒绝 `"00:00"`**。
- **数量单位换算至 `MWh`**（设 `hours = interval_min / 60`）：
  - `MWh`: `v`
  - `kWh`: `v / 1000`
  - `MW`: `v * hours`（`MW` 仅表示时段平均功率）
  - `kW`: `(v / 1000) * hours`
- **价格单位换算至 `CNY/MWh`**：
  - `CNY/MWh`: `v`
  - `CNY/kWh`: `v * 1000`
- **十进制文本格式正则**：`^[+-]?[0-9]{1,10}(?:\.[0-9]{1,6})?$`（整数部分 ≤ 10 位、小数部分 ≤ 6 位；拒绝空值、科学计数法、千分位、NaN、Inf、带单位字符）。
- **JSON 序列化规则**：所有 `Decimal` 金额/电量均输出为十进制字符串（`decimal_text` 去末尾无效零）；`display.*` 字段经 `ROUND_HALF_UP` 四舍五入（金额 2 位小数，`avg_cost` 4 位小数）。

---

## 5. 行级与结构问题码清单（`issues` 表，共 12 个）

统一问题对象结构：
```json
{
  "code": "DUPLICATE_SLOT",
  "severity": "error",
  "series_id": "DEMO_POINT",
  "slot": 18,
  "source_rows": [19, 97],
  "field": "slot",
  "message": "DEMO_POINT 的第 18 时段重复出现（源行 19、97）",
  "hint": "请删除多余记录后重新导入；系统不会自动去重。"
}
```

| `code` | `severity` | 阻断计算 | 触发条件与处理原则 |
| --- | --- | --- | --- |
| `BAD_ROW` | `error` | 是 | CSV 单行列数与表头不一致 |
| `EMPTY_DATA` | `error` | 是 | 仅有表头、没有任何数据记录 |
| `BAD_TEXT` | `error` | 是 | `gridcheck_v1` 节点名为空或含控制字符 |
| `BAD_DATE` | `error` | 是 | `gridcheck_v1` 的`交易日期`格式无效 |
| `MIXED_SCOPE` | `error` | 是 | `gridcheck_v1` 的`交易日期`与元数据 `delivery_date` 不一致 |
| `BAD_SLOT` | `error` | 是 | 时段标签非法、未对齐或越界（非法时段不占用合法格） |
| `BAD_NUMBER` | `error` | 是 | 空值、NaN、Inf、科学计数法、千分位、带单位或位数超限（不重复记缺失） |
| `NEGATIVE_TOTAL` | `error` | 是 | 电量或负荷总量 `< 0` |
| `DUPLICATE_SLOT` | `error` | 是 | 同一 `series_id` 的同一 `slot` 出现 ≥ 2 行（`source_rows` 报出全部源行号） |
| `MISSING_SLOT` | `error` | 是 | 某已声明序列在 `1..N` 中缺少记录（`source_rows` 为空数组 `[]`） |
| `ZERO_VALUE` | `info` | 否 | 合法的零电量或零价格（仅作提示保留） |
| `NEGATIVE_PRICE` | `info` | 否 | 合法的负电价（仅作提示保留，不判错） |

> `MISSING_DAY` 属于导入批次汇总，见第 3.4 节。

---

## 6. 异常类、HTTP 状态码与 CLI 退出码映射

统一错误响应 JSON 信封（所有 HTTP 4xx/5xx 及 CLI `--json` 异常共用）：

```json
{
  "error": {
    "code": "INVALID_DATASET",
    "message": "数据集存在阻断问题，请先处理数据问题",
    "dataset_id": "ds_...",
    "hint": "修复源文件后重新导入新批次；不会沿用旧结果或自动补零。",
    "details": []
  }
}
```

| 异常类 / 错误码 | HTTP 状态码 | CLI 退出码 | 常见场景 |
| --- | :---: | :---: | --- |
| `PowerInputError` (`INVALID_META` / `LOOKAHEAD` / `INVALID_CSV` / `INVALID_PARAMS` / `INVALID_INPUT` / `INVALID_JSON` / `INVALID_FILE` / `INVALID_CONFIG` 及仿真校验码 `BID_LIMIT` / `ORDER_LIMIT` / `QUOTA_EXCEEDED` / `NO_BIDS` / `NO_ORDERS` / `NO_SUBMISSION` / `NOT_CANCELLABLE` / `INVALID_DIRECTION` / `INVALID_SEGMENTS` / `INVALID_LOAD`) | `422` | `2` | 元数据缺/错/多余字段、事前时间越界、CSV 缺表头/错列、参数非法、文件无法读取/非 UTF-8、未知查询参数、仿真申报越界或不符合约束 |
| `PowerLimitError` (`LIMIT_EXCEEDED`) | `413` | `2` | JSON > 12 MiB、标准 CSV > 5 MiB 或超过 10,000 条，v2 限制见第 3.4 节 |
| `PowerNotFoundError` (`NOT_FOUND`) | `404` | `2` | 数据集/运行/样例/仿真场景或场次/静态资源不存在 |
| `PowerBlockedError` (`INVALID_DATASET` / `WRONG_KIND` / `STAGE_LOCKED` / `SETTLEMENT_NOT_READY`) | `409` | `3` | 对 `invalid` 批次请求计算、跨类型操作（如对 `grid96` 做 `review`）、仿真阶段未解锁/已结束或日前未出清请求结算 |
| `PowerRuleError` (`RULE_UNVERIFIED`) | `409` | `3` | 未知模型 ID 或未核验/不匹配的省级规则 |
| `FORBIDDEN_ORIGIN`（P3-A HTTP 层） | `403` | — | 跨站 `Origin`、`Origin: null`、`Sec-Fetch-Site: cross-site` |
| `METHOD_NOT_ALLOWED`（P3-A HTTP 层） | `405` | — | 对端点使用了不支持的 HTTP 方法 |
| `PowerStorageBusyError` (`DATABASE_BUSY`) | `503` | `1` | SQLite 写锁超时（可重试） |
| `PowerStorageVersionError` (`STORAGE_VERSION_UNSUPPORTED`) | `500` | `1` | 打开高于当前程序支持版本的数据库（拒写、不自动清库） |
| `INTERNAL_ERROR` | `500` | `1` | 未预期内部异常（不暴露敏感路径或环境变量） |

---

## 7. SQLite 数据库结构（`power.sqlite3`，`PRAGMA user_version = 3`）

每个请求独立连接，强制启用 `PRAGMA foreign_keys = ON` 与 `PRAGMA busy_timeout = 5000`，使用 `isolation_level=None` + 显式 `BEGIN IMMEDIATE` 事务。

| 表名 | 主键 / 唯一约束 | 字段与说明 |
| --- | --- | --- |
| `datasets` | `PK(id)`, `UNIQUE(fingerprint)` | `id, fingerprint, meta_json, source_digest, parser_version, status('valid'\|'invalid'), created_at, row_count` |
| `observations` | `PK(dataset_id, source_row)`, `FK(dataset_id) ON DELETE CASCADE` | `dataset_id, source_row, series_id, slot, raw_json, normalized_json`；索引 `idx_observations_series_slot(dataset_id, series_id, slot)` |
| `issues` | `PK(dataset_id, seq)`, `FK(dataset_id) ON DELETE CASCADE` | `dataset_id, seq, code, severity('error'\|'warning'\|'info'), series_id, slot, source_rows_json, field, message, hint` |
| `runs` | `PK(id)`, `UNIQUE(fingerprint)`, `FK(dataset_id) ON DELETE RESTRICT` | `id, fingerprint, dataset_id, operation, model_id, engine_version, params_json, result_json, created_at`；索引 `idx_runs_dataset(dataset_id, created_at)` |
| `notices` | `PK(id)`, `UNIQUE(source, doc_number, content_digest)` | 市场、标题、发布时间、生效日、来源链接、摘要与前版 `supersedes_id` |
| `alerts` | `PK(id)`, `UNIQUE(dedup_key)` | 规则、市场、组合、交割日、可选 `run_id`、级别、指标值、阈值、消息和创建时间 |
| `sim_sessions` | `PK(id)`, `UNIQUE(scenario_id, attempt_no)` | `id, scenario_id, role('power'\|'seller'), attempt_no(>=1), status('in_progress'\|'completed'), state_json, created_at, updated_at`（`state_json` 内保存 v2 `node_count(1..5)`、峰平谷集中竞价与滚动撮合记录、96 点多节点日前出清结果及可选结算快照）；索引 `idx_sim_sessions_scenario(scenario_id, attempt_no)`、`idx_sim_sessions_created(created_at)` |

完整字段与索引见 [schema.sql](../../powerkit/schema.sql)。普通存储首次打开已有 v1 或 v2 库会先生成 `power.sqlite3.bak-v1-<UTC时间戳>` 或 `power.sqlite3.bak-v2-<UTC时间戳>` 备份再迁移至 v3，见[回退说明](QUICKSTART.md)。只读 MCP 不建库、不迁移。

**标准 CSV 幂等指纹公式（SHA-256 十六进制小写）：**
- `source_digest = sha256(utf8(csv_text.lstrip(single_BOM).replace("\r\n", "\n").replace("\r", "\n")))`
- `dataset.fingerprint = sha256(utf8(f"{source_digest}\n{canonical_json(meta.to_dict())}\n{PARSER_VERSION}"))`
- `run.fingerprint = sha256(utf8(f"{dataset.fingerprint}\n{operation}\n{model_id}\n{engine_version}\nresult-v2\n{canonical_json(params)}"))`

---

`ingest-table` 使用原文件字节的 SHA-256 作为 `source_digest`。解析器版本为 `tabular-1/` 加列映射、工作表、表头行、编码与扩展名组成的规范 JSON 的 SHA-256。各日元数据参与各自批次的指纹计算。

## 8. 运行快照 JSON 结构（`runs.result_json`）

### 8.1 公共顶层字段

```json
{
  "run_id": "run_...",
  "dataset_id": "ds_...",
  "operation": "review",
  "market": "JS",
  "portfolio_id": "DEMO_01",
  "price_point": "DEMO_POINT",
  "delivery_date": "2026-12-20",
  "interval_min": 60,
  "model_id": "same_point_demo_v1",
  "engine_version": "1.0.0",
  "source_kind": "synthetic",
  "is_simulation": true,
  "params": {},
  "assumptions": {
    "model_id": "same_point_demo_v1",
    "engine_version": "1.0.0",
    "is_simulation": true,
    "notice": "教学测算，未核验省级结算",
    "description": ["..."],
    "not_covered": ["零售收入", "输配电价", "税费", "辅助服务", "分摊与考核", "追退补", "复杂差价合约"],
    "rule_scope": "教学演示模型，未绑定省级官方规则；不得据此宣称官方结算结果。"
  },
  "created_at": "2026-12-22T15:00:00+00:00",
  "result": {}
}
```

> `reused`（布尔）属于请求响应元数据，**不写入** `runs.result_json` 快照。

### 8.2 三类 `result` 负载结构

- **`review`（`ReviewResult`）**：
  - `summary`：`slot_count`, `q_contract`, `q_da`, `q_actual`, `da_adjust_mwh`, `rt_deviation_mwh`, `contract_cost`, `da_adjust_cost`, `rt_deviation_cost`, `total_cost`, `ref_cost`, `spread_effect`, `avg_cost`（可为 `null`），以及 `display`（金额 2 位、`avg_cost` 4 位或 `null`）。
  - `slots[]`：按 `slot` 升序，每项含输入 6 字段、派生 8 字段、`display` 与 `source_rows[]`。
  - `top_spread[]`：非零价差效应按 `|spread_effect|` 降序、同值按 `slot` 升序取前 3（`slot, spread_effect, abs_spread_effect, display, source_rows`）。
  - `top_volume[]`：非零实时偏差按 `|rt_deviation_mwh|` 降序、同值按 `slot` 升序取前 3（`slot, rt_deviation_mwh, abs_rt_deviation_mwh, source_rows`）。
- **`compare`（`CompareResult`）**：
  - `scenarios[]`：每项含 `id, load_factor, da_shift, rt_shift, cost_a, cost_b, delta_b_minus_a, net_a, net_b, abs_a, abs_b, display{cost_a, cost_b, delta_b_minus_a}, slots[]`。
  - `worst_by_plan`：`{"a": {"cost", "scenario_id", "display_cost"}, "b": {"cost", "scenario_id", "display_cost"}}`。
- **`check`（`CheckResult`）**：
  - `notice`：`"单价金额检查，合约信息不足"`。
  - `series[]`：按节点分组，每项含 `series_id, node, total_mwh, total_amount, display{total_amount}, slots[]{slot, energy_mwh, avg_load_mw, price, amount, display{amount}, source_rows}`。
