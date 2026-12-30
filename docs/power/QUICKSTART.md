# PowerDesk（`powerkit`）快速上手指南

如果手里已有现货电价表、零售客户曲线或外部结算单，可直接从[现货研究与对账](BUSINESS.md)开始。页面内置示例支持先看结果，再下载表头替换数据。

本指南帮助你在本机 5 分钟内跑通数据导入、单日复盘、事前 A/B 方案比较与错误定位。完整字段定义见 [DATA_DICTIONARY.md](./DATA_DICTIONARY.md)，数学公式见 [MODELS.md](./MODELS.md)，1–5 节点 96 点三阶段电力交易教学仿真见 [SIMULATION.md](./SIMULATION.md)。

> **边界提示**：所有输出均为教学模拟测算（`same_point_demo_v1` / `energy_check_v1`），未核验任何省级官方结算规则。

---

## 1. 环境准备

需要 Python `>= 3.11`。首次使用时创建虚拟环境：

```bash
# 在仓库根目录执行
python3 -m venv .venv-power
.venv-power/bin/pip install -e .
.venv-power/bin/pip check
.venv-power/bin/powerkit --version   # 输出: powerkit 0.1.0
```

### 环境变量

PowerDesk **不读取 `.env` 文件**，仅识别以下 3 个显式环境变量：

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `POWER_HOME` | `~/.powerkit` | SQLite 数据库存放目录（库文件 `power.sqlite3`） |
| `POWER_HOST` | `127.0.0.1` | Web 监听地址（默认仅本机可访问） |
| `POWER_PORT` | `7861` | Web 监听端口（端口被占用时会明确报错退出，不会终止占用进程） |

---

## 2. 一键体验内置样例（`powerkit demo`）

建议先用临时目录隔离演示数据，避免污染默认 `~/.powerkit`：

```bash
export POWER_HOME="$(mktemp -d)"

# 1. 24 点教学复盘（预期退出码 0，总成本 85,400.00 元，价差效应 +200.00 元）
.venv-power/bin/powerkit demo review24

# 2. 96 点教学复盘（预期退出码 0，日汇总与 review24 完全一致）
.venv-power/bin/powerkit demo review96 --json

# 3. 24 点事前 A/B 方案比较（预期退出码 0，base 下 B−A -200，low_rt 下 +200）
.venv-power/bin/powerkit demo plan24

# 4. GridCheck 96 点单价金额检查（预期退出码 0，2,400 MWh / 720,000.00 元）
.venv-power/bin/powerkit demo grid96

# 5. 问题文件演示（预期退出码 3，报第 18 时段重复与第 35 时段缺失，不做计算）
.venv-power/bin/powerkit demo broken96 --json
```

> 同一份数据重复运行会命中 SHA-256 指纹幂等复用（`--json` 返回 `"reused": true` 与相同的 `dataset_id`/`run_id`）。

---

## 3. 导入并计算你自己的数据（`ingest` → `run`）

### 步骤 1：准备 `meta.json`、`data.csv`（和 `params.json`）

- 可直接复制 `powerkit/samples/` 下对应类型的模板修改：
  - 复盘：`review24/meta.json` + `review24/data.csv`
  - 事前比较：`plan24/meta.json` + `plan24/data.csv` + `plan24/params.json`
  - GridCheck 核对：`grid96/meta.json` + `grid96/data.csv`
- 注意要点：
  - 文件编码须为 **UTF-8**（允许单个 BOM），逗号分隔，最多 5 MiB / 10,000 条数据行。
  - `plan_v1` 必须同时填写 `available_at` 和 `as_of`（带时区偏移），满足 `available_at <= as_of < 交付日 00:00:00+08:00`，且 CSV 表头不得包含 `q_actual`/`p_rt`。
  - 使用 `label="end"` 时允许 `24:00`（拒绝 `00:00`）；使用 `label="start"` 时允许 `00:00`（拒绝 `24:00`）。

### 步骤 2：校验并导入（`powerkit ingest`）

```bash
.venv-power/bin/powerkit ingest \
  --csv powerkit/samples/review24/data.csv \
  --meta powerkit/samples/review24/meta.json \
  --json
```

成功且无阻断错误时退出码为 `0`，返回 `dataset_id`（例如 `ds_...`）。若文件存在时段缺失/重复/数值错误，批次仍会落库并标为 `status: "invalid"`，退出码为 `3`，返回问题总数和前 500 条问题。更多记录可用 `powerkit issues DATASET_ID --offset 500 --limit 500 --json` 分页读取。

### 步骤 3：执行计算（`powerkit run`）

每个批次只能执行与其用途匹配的操作。上一步导入的是复盘数据，使用第一条命令。另两条命令分别需要先导入计划和 GridCheck 数据。

```bash
# 替换 DATASET_ID 为对应批次的 dataset_id
.venv-power/bin/powerkit run --dataset DATASET_ID --operation review --json

# 事前 A/B 方案比较（compare 必填 --params）
.venv-power/bin/powerkit run --dataset DATASET_ID --operation compare \
  --params powerkit/samples/plan24/params.json --json

# GridCheck 单价金额检查
.venv-power/bin/powerkit run --dataset DATASET_ID --operation check --json
```

---

## 4. 启动本地 Web 服务

```bash
./start_power.sh
# 或
.venv-power/bin/powerkit web --host 127.0.0.1 --port 7861
```

健康检查：

```bash
curl http://127.0.0.1:7861/api/v1/health
# {"status":"ok","product":"PowerDesk","version":"0.1.0","schema_version":1}
```

打开 http://127.0.0.1:7861 ，在“样例”中选择 `review24`，点击“开始复盘”。选择台账第 19 时段，核对源行 20、实时偏差费用 600 元和价差效应 +200 元。点击“导出 Excel”或“导出 MD”保存结果。

切换到 `plan24`，点击“计算方案”，再把情景从 `base` 切到 `low_rt`。B−A 从 −200 元变为 +200 元。修改参数后需要重新计算才能导出。刷新后可从当前批次的“历史记录”点击运行编号重开快照。更多入口见[功能清单](STATUS.md)。

---

## 5. 常见错误速查

| 现象 / 错误码 | 退出码 | 常见原因与修复方式 |
| --- | :---: | --- |
| `INVALID_FILE`（非 UTF-8 文本） | `2` | Excel 导出的 CSV 可能是 GBK/GB18030，请另存为 UTF-8 CSV。GridCheck 可改用 `ingest-table` 读取 GB18030 或 XLSX |
| `INVALID_META` | `2` | `meta.json` 缺少必填字段、多出未声明字段、拼错枚举值，或 `model_id` 与 `kind` 不匹配 |
| `LOOKAHEAD` | `2` | `plan_v1` 的 `available_at > as_of` 或 `as_of >= 交付日零点`；请核对决策截止时点与时区偏移 |
| `BAD_SLOT` | `2`/`3` | `label="start"` 混入 `24:00`、`label="end"` 混入 `00:00`，或分钟未按 15/60 对齐 |
| `BAD_NUMBER` | `3` | 含空值、科学计数法、千分位逗号、带单位字符，或整数超 10 位 / 小数超 6 位 |
| `INVALID_DATASET` | `3` | 对存在阻断错误（`invalid`）的批次执行计算；须修复源文件后重新导入新批次 |
| `WRONG_KIND` | `3` | 跨类型操作（例如对 `gridcheck_v1` 执行 `review` 或 `compare`） |
| 端口已被占用 | `1` | 传入 `--port 7862` 或设置 `POWER_PORT=7862`；工具不会杀死已有进程 |

---

## 6. 数据备份与代码回退

1. 停止 Web、CLI 写入及 MCP 进程。复制整个 `POWER_HOME` 到新的备份目录，保留原目录。
2. 首次由普通存储打开旧版库时会先生成同目录备份（旧 v1 库备份为 `power.sqlite3.bak-v1-<时间戳>`，旧 v2 库备份为 `power.sqlite3.bak-v2-<时间戳>`），再迁移至 v3（增建 `sim_sessions` 等缺失表）。只读 MCP 不迁移。健康接口的 `schema_version: 1` 表示导入契约版本。
3. 如需回退到旧版，在仓库根目录运行以下命令（旧 v2 备份按同样方式复制为独立空目录中的 `power.sqlite3` 并检出对应 v2 版本代码即可恢复）。旧版只读取迁移前的副本，迁移后新增的数据仍在原目录中。

```bash
git worktree add --detach ../powerkit-v1 fe56b2d
restore="$(mktemp -d)"
# 将路径换成实际选定的 v1 备份（若回退到 v2 版本代码则替换为 power.sqlite3.bak-v2-时间戳）
cp "/path/to/power.sqlite3.bak-v1-时间戳" "$restore/power.sqlite3"
python_bin="$PWD/.venv-power/bin/python"
(cd ../powerkit-v1 && POWER_HOME="$restore" "$python_bin" -m powerkit.cli datasets --json)
```

全量验证命令和结果见[验收记录](ACCEPTANCE.md)。
