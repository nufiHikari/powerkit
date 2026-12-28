# PowerDesk 最终集成验收

2026-12-23 在 `main` 基线 `fe56b2d` 及工作区完整改动上执行，版本 `0.1.0`。使用临时 `POWER_HOME` 与合成数据。**本地教学测算与数据核对通过验收**，未核验省级结算。

## 结果摘要

| 检查 | 实测结果 |
| --- | --- |
| 回归 | 17 个模块，168 项通过，0 失败、0 错误、0 跳过。比独立基线 85 项增加 83 项 |
| 分发 | 仓库外新建虚拟环境，从本地 wheel 目录禁用索引安装 `powerkit[mcp]`。包内 50 个项目文件与源码一致，含 SQL、五组样例、规则包和七个前端文件。依赖检查通过 |
| 跨版本 | 用 `fe56b2d` 的 CLI 创建 v1 复盘库。安装包升级至 v2，备份仍为 v1，重跑 `review24` 的 `run_id` 和完整 `result` 均一致 |
| 浏览器 | Chrome 在 1440×900、1280×720、390×844 三档视口跑完五组样例与历史重开。页面无整体横向溢出，未观察到控制台错误或外部域名请求 |
| 只读 MCP | SDK 1.30.0 分别通过 stdio、Streamable HTTP 初始化，列出并实际调用全部五个工具，均成功 |

## 扩展功能核对

| 模块 | 预期及实测一致 | 复查入口 |
| --- | --- | --- |
| 组合汇总 | 四天覆盖三天，含负价日，缺 12 月 3 日。14,400 元 ÷ 144 MWh = 100 元/MWh，覆盖率 0.75 | [汇总测试](../../tests/test_power_aggregation.py) |
| 多日 GridCheck | 换算后电量不重复乘时长，2,400 MWh、720,000 元。整日缺失报 `MISSING_DAY` | [表格测试](../../tests/test_power_tabular.py) |
| 双区出清 | 基准 A→B 30 MW，成本 57,000 元，A/B 增量价 300/600。放开、负价、缺供场景总成本分别为 36,000、−4,000、605,000 元 | [出清测试](../../tests/test_power_clearing.py) |
| 储能 | 实现价 100、300，预测价 300、100，固定窗口、事前计划、事后上限净收益分别为 200、0、200 元 | [储能测试](../../tests/test_power_storage_dispatch.py) |
| 滚动回测 | 两日首时段预测 4、5 MWh，MAE 4.5 MWh，WAPE 0.5，成本变化 −3,600 元 | [预测测试](../../tests/test_power_forecast.py) |
| 规则 | 未核验、重叠或口径不匹配时阻断，未启用正式省级规则 | [规则测试](../../tests/test_power_provincial_rules.py) |
| 本地扩展 | 公告去重和修订、告警冷却与并发、解释失败回退、只读隔离、迁移回滚通过 | [扩展测试](../../tests/test_power_p55.py) |

### 独立求解器对照

用 `learn-clearing --export-pypsa` 分别生成四个预设的脚本，在独立环境使用 PyPSA 1.4.0 和 HiGHS 1.16.1 求解。四组最优成本和联络线潮流均与内置计算一致。

| 预设 | 潮流 MW | 总成本 元 | 内置右侧增量价 A/B | 求解器对偶价 A/B |
| --- | ---: | ---: | --- | --- |
| `base` | 30 | 57,000 | 300 / 600 | 300 / 600 |
| `open` | 100 | 36,000 | 600 / 600 | 300 / 300 |
| `negative` | 40 | −4,000 | −50 / −50 | −50 / −50 |
| `shortage` | 10 | 605,000 | 300 / 10,000 | 300 / 10,000 |

`open` 时风电和火电刚好满发，继续增加 0.001 MW 负荷需要燃气补足。此处成本曲线有拐点，求解器返回左侧斜率 300，教学模型按[右侧增量](MODELS.md)报告 600。两种价格口径应分开解读。

## 从运行快照导出

在仓库根目录用以下命令生成复盘报告。重复写入同一路径会返回退出码 2，确认替换时可加 `--overwrite`。

```bash
source .venv-power/bin/activate
export POWER_HOME="$(mktemp -d)"
run_id="$(powerkit demo review24 --json | python -c 'import json,sys; print(json.load(sys.stdin)["run_id"])')"
powerkit export --run "$run_id" --format xlsx --out review.xlsx
powerkit export --run "$run_id" --format md --out review.md
```

也可调用 `GET /api/v1/runs/{run_id}/export?format=xlsx`，或将格式改为 `md`。未知运行返回 404，非法格式返回 422。导出读取已存快照，复盘表中的 N、O 列与日报为引擎静态值。新建文件使用同目录临时文件刷盘后通过硬链接原子发布，要求目标文件系统支持硬链接。显式覆盖使用 `os.replace`。

## 样例与核对结果

| 样例 | 预期与实测一致 | 下载 |
| --- | --- | --- |
| review24 | 实际用电 243 MWh，总成本 85400 元，参考成本 85200 元，均价 351.4403 元/MWh。第 19 时段价差效应为 200 元 | [复盘工作簿](acceptance/review.xlsx) · [日报](acceptance/review.md) |
| review96 | 日汇总同 review24，第 73 至 76 时段各 1225 元，价差效应各 50 元 | 用 review96 替换上方样例名 |
| plan24 | base 中 B 比 A 少 200 元，low_rt 中 B 比 A 多 200 元 | [方案对比](acceptance/compare.xlsx) |
| grid96 | 节点 A 共 2400 MWh、720000 元。单价金额检查，合约信息不足 | [单价检查](acceptance/check.xlsx) |
| broken96 | 第 18 时段重复，第 35 时段缺失。退出码 3，计算被阻断 | 无运行快照 |

Chrome 实测复盘、方案比较和单价检查分别下载 Excel 与 Markdown，六个文件均可读。第 19 时段显示源行 20、实时偏差费用 600 元与价差效应 +200 元。更改负荷系数后两个导出按钮均禁用。问题批次清空旧结果并阻断计算。刷新后从历史记录重开 GridCheck 快照。以下为 P4 留存的合成样例截图。

![复盘结果与导出按钮](acceptance/review24.png)

![日前比较与导出按钮](acceptance/plan24.png)

## 验证范围

在项目虚拟环境执行以下命令，Python 3.12.3、FastAPI 0.168.4、Uvicorn 0.58.0、Pydantic 2.14.4、httpx 0.29.0、openpyxl 3.1.5。

```bash
source .venv-power/bin/activate
export POWER_HOME="$(mktemp -d)"
python -m compileall -q powerkit tests
python -m unittest discover -s tests -p 'test_power_*.py' -v
python -m pip check
git diff --check
git status --short
```

openpyxl 核对公式、引用范围和静态值。另用独立 Python 公式引擎 `formulas 1.3.4` 读取本轮导出的两个工作簿并计算“逐时复算”表。下表为实际计算值，均价保留四位小数。本机 LibreOffice Calc 25.2.5.2（`/opt/libreoffice25.2/program/soffice`）以无界面模式打开两份原始工作簿并另存至临时目录。读回下表八个单元格的缓存值，均与独立引擎一致。未验证 Excel 客户端重算或图形界面显示。不支持公式的阅读器可查看“日报”。

| 工作簿 | 总成本 | 价差效应 | 与引擎差额 | 均价 |
| --- | --- | --- | --- | --- |
| review24 | K26 = 85400 | M26 = 200 | P26 = 0 | B27 = 351.4403 |
| review96 | K98 = 85400 | M98 = 200 | P98 = 0 | B99 = 351.4403 |

## 仓库外离线安装

先在可获取依赖的环境构建 wheel 及依赖，再在全新目录离线安装。以下命令包含可选 MCP 依赖。两次构建的 `powerkit-0.1.0-py3-none-any.whl` SHA-256 均为 `489c0eefe22fc5d0b78aed14342f6522a840ba73d6214dae9b05fb608f9c9d30`。

```bash
# 预备依赖，仅需一次
deps="$(mktemp -d)"
.venv-power/bin/pip wheel '.[mcp]' --wheel-dir "$deps"

# 从此处开始离线验收
export PIP_NO_INDEX=1 PIP_FIND_LINKS="$deps"
.venv-power/bin/python -m zipfile -l "$deps"/powerkit-*.whl
v="$(mktemp -d)"
python3 -m venv "$v"
cd "$(mktemp -d)"
"$v/bin/pip" install 'powerkit[mcp]==0.1.0'
"$v/bin/pip" check
export POWER_HOME="$(mktemp -d)"
"$v/bin/powerkit" demo review24 --json > run.json
id=$("$v/bin/python" -c 'import json; print(json.load(open("run.json"))["run_id"])')
"$v/bin/powerkit" export --run "$id" --format xlsx --out review.xlsx
"$v/bin/powerkit" export --run "$id" --format md --out review.md
"$v/bin/python" -c 'from openpyxl import load_workbook; assert load_workbook("review.xlsx")["逐时复算"]["K26"].value == "=SUM(K2:K25)"; assert "85400.00" in open("review.md").read()'
```
