# PowerDesk 电力交易教学仿真（P6 · v2）

> **教学声明**：电力交易仿真模块输出均带有提示“**教学仿真，非真实交易或结算依据**”。所有场景参数、96 点预测曲线与市场对手盘均为本地内置的确定性合成数据，仅用于理解“峰平谷中长期交易 + 多节点 96 点日前现货出清 + 月度完整科目结算”全流程，不代表任何省级电力交易中心或电网企业的真实规则与结算单据。

---

## 1. 功能概览与模块对应关系

本模块在单机离线环境下提供单人多阶段电力市场训练闭环，支持在创建场次时选择 **1–5 个电网节点**（默认 `2` 节点）并以**发电企业**（`power`）或**售电企业**（`seller`）身份参训，全流程采用 **96 个 15 分钟时段**（`00:00`–`23:45`）与**峰/平/谷**三时段模型：

| 页签 / 模块 | 对应内容与核心能力 |
| --- | --- |
| **我的仿真** | 浏览内置训练场景、选择电网节点数（`1–5` 节点）与参训角色（发电企业 `power` / 售电企业 `seller`）创建场次；查看历史记录（含节点数、序号 `attempt_no`、状态与合约电量），点击已完成场次进入**只读历史模式** |
| **基础信息** | 查看当前场次节点数、节点燃料基准价、链式联络线极限、峰平谷时段权重；展示发电企业二次煤耗/环保/空载成本或售电企业代理客户输配电价与 96 点典型负荷曲线，以及 96 点市场价格/节点负荷/新能源预测表与趋势图 |
| **交易列表** | 按顺序展示三阶段解锁状态（`待进行` → `进行中` → `已完成`）、按资产/客户汇总的中长期净合约电量与金额快照，以及各阶段申报页与独立结果页入口 |
| **月度集中竞价** | 按“机组/客户 × 峰/平/谷 × 最多 3 段”申报电量与价格（支持单段提交、一次提交该组 3 段、未出清撤单）；展示持仓统计（按时段/按资产汇总）与申报/撤销/已成交三类记录；表单输入通过 `localStorage` 自动保存草稿 |
| **出清结果（独立页）** | 展示峰/平/谷三时段各自独立统一出清价、供需阶梯累计曲线图表与明细表、本方分时段/分资产成交汇总与出清成交记录（未出清时提示“尚未出清”） |
| **月度滚动撮合** | 按峰/平/谷分时段查看实时买卖盘口（档位、电量、价格、包数 `order_count`）、行情统计与均价/成交量走势图；支持每 4 秒自动推进确定性行情（`tick`）、查看 96 点电量分解曲线、三时段单笔/全部提交与撤单、申报/撤销/已成交记录与草稿保存 |
| **滚动结果（独立页）** | 展示收盘轮次、本方委托与成交统计、峰平谷各时段市场与本方汇总、按资产汇总、全阶段走势图及累计中长期净合约（未完成时提示“尚未完成”） |
| **日前交易** | 发电侧按机组查看 96 点可用出力并提交 `1–10` 段严格递增容量报价；售电侧按代理客户编辑 96 点负荷曲线（默认预填典型负荷，支持草稿恢复）；校验通过后执行多节点 96 点日前出清 |
| **日前结果（独立页）** | 展示各节点平均边际电价、系统调度费用、跨线潮流与缺供电量摘要，绘制 96 点多节点电价曲线与负荷/潮流曲线，列出 96 时段完整明细表与方法说明（未出清时提示“尚未出清”） |
| **结算报告（独立页）** | 日前出清后解锁；支持点击 **“重新计算结算”**（含已完成只读场次，基于不可变状态幂等重算）；展示全部 16 项结算科目明细及 **月结算 / 日结算 / 96 时段分时结算** 三层对账报表 |

---

## 2. 快速使用指南

### 2.1 Web 界面操作步骤

1. 启动本地工作台并访问 `http://127.0.0.1:7861`：
   ```bash
   ./start_power.sh
   # 或显式指定独立数据目录
   POWER_HOME=~/.powerkit .venv-power/bin/powerkit web --host 127.0.0.1 --port 7861
   ```
2. 在顶部导航栏点击 **“电力交易仿真”** 进入“我的仿真”首页。
3. 在场景卡片中选择 **“电网节点数”**（`1`–`5` 节点，默认 `2` 节点），点击 **“以发电企业开始”** 或 **“以售电企业开始”** 创建场次（可先切换到左侧 **“基础信息”** 查看多节点参数与 96 点预测）。
4. 按顺序完成三阶段交易（未提交的表单草稿自动保存在浏览器 `localStorage` 的 `powerkit-sim-draft:<sessionId>:<stage>` 键下，刷新或重进自动恢复，提交或完成后清理）：
   - **月度集中竞价**：选择机组/客户与峰/平/谷时段 → 填写 1–3 段电量与报价 → 点击“一次提交该组 3 段”或单段提交 → 点击“出清并发布结果”自动跳转至 **“出清结果”**。
   - **月度滚动撮合**：开启或手动点击推进确定性行情（默认每 4 秒自动刷新一轮，离开页面或收盘时自动停止定时器）→ 按资产填写峰/平/谷买卖委托并提交 → 点击“完成滚动撮合”跳转至 **“滚动结果”**。
   - **日前交易**：发电侧核对各机组容量分段报价，售电侧核对或编辑各代理客户 96 点负荷 → 提交申报 → 点击“出清并发布结果”跳转至 **“日前结果”**。
5. 点击左侧 **“结算报告”** 查看月度综合结算科目及月/日/96 时段报表（可点击“重新计算结算”刷新结算快照）。在“我的仿真”历史列表中打开已完成场次时，界面顶部提示“**已完成历史场次 · 只读**”，所有交易阶段申报表单与写操作均隐藏/禁用，仅保留查看切换与结算幂等重算。

### 2.2 CLI 演示与分步操作

开启 `--json` 时，`stdout` 严格输出单行 JSON：

```bash
export POWER_HOME="$(mktemp -d)"

# 1. 一键运行三阶段完整演示（默认 2 节点，支持 --nodes 1..5）
.venv-power/bin/powerkit sim-demo --role power --json
.venv-power/bin/powerkit sim-demo --role seller --nodes 3 --json

# 2. 分步交互：创建 2 节点发电企业场次并依次完成三阶段与结算
sid=$(.venv-power/bin/powerkit sim-start --scenario monthly_2026_01 --role power --nodes 2 --json \
  | .venv-power/bin/python -c "import json,sys; print(json.load(sys.stdin)['session_id'])")

.venv-power/bin/powerkit sim-central-bid "$sid" --asset coal_1 --period peak --segment 1 --quantity 2000 --price 310 --json
.venv-power/bin/powerkit sim-central-bid "$sid" --asset wind_1 --period valley --segment 1 --quantity 400 --price 180 --json
.venv-power/bin/powerkit sim-central-clear "$sid" --json

.venv-power/bin/powerkit sim-rolling-order "$sid" --asset coal_1 --period peak --direction sell --quantity 1500 --price 375 --json
.venv-power/bin/powerkit sim-rolling-tick "$sid" --json
.venv-power/bin/powerkit sim-rolling-close "$sid" --json

cat > "$POWER_HOME/da_power.json" <<'EOF'
{
  "units": [
    {
      "asset_id": "coal_1",
      "segments": [
        {"start_mw": "0", "end_mw": "150", "price_yuan_mwh": "240"},
        {"start_mw": "150", "end_mw": "300", "price_yuan_mwh": "300"}
      ]
    },
    {
      "asset_id": "wind_1",
      "segments": [
        {"start_mw": "0", "end_mw": "100", "price_yuan_mwh": "0"}
      ]
    }
  ]
}
EOF
.venv-power/bin/powerkit sim-day-ahead-submit "$sid" --input "$POWER_HOME/da_power.json" --json
.venv-power/bin/powerkit sim-day-ahead-clear "$sid" --json
.venv-power/bin/powerkit sim-settlement-calc "$sid" --json
.venv-power/bin/powerkit sim-settlement "$sid" --json
```

---

## 3. 内置场景与多节点 96 点全局模型（`monthly_2026_01` v2.0）

内置场景 **“电力交易月度综合训练 · 2026-01”**（版本 `2.0`）设定交易月份为 `2026-01`（共 `31` 天），申报价格范围 `0–1500` 元/MWh，缺供惩罚价 `1500` 元/MWh。

### 3.1 96 点粒度、峰平谷映射与分解权重

- **时间粒度**：典型日划分为 **96 个 15 分钟时段**（`slot = 1..96`，显示起点标签 `00:00`, `00:15`, ..., `23:45`），单时段电量 $= \text{MW} \times 0.25\text{ MWh}$。原 24 小时基础序列按每小时连续重复 4 次扩展为 96 点。
- **峰平谷划分**（按 `hour = (slot - 1) // 4`，每个时段各占 8 小时 / 32 个 15 分钟点）：
  - `peak`（峰段）：小时 `[8, 9, 10, 11, 14, 15, 16, 17]`
  - `flat`（平段）：小时 `[6, 7, 12, 13, 18, 19, 20, 21]`
  - `valley`（谷段）：小时 `[0, 1, 2, 3, 4, 5, 22, 23]`
- **合约分解权重**：`contract_weights_96` 由典型日总负荷曲线占比生成，前 95 点按 `ROUND_HALF_UP` 保留 8 位小数，第 96 点取 $1 - \sum_{i=1}^{95} w_i$，96 点之和严格等于 `1`；各时段权重 `period_weights[p]` 等于该时段 32 个 slot 权重之和，三者合计严格等于 `1`。

### 3.2 可选节点数（1–5 节点）与资产配置

- **节点与燃料基准价**：取 `A, B, C, D, E` 前 `node_count` 个节点，节点燃煤基准价分别为 `A=800`、`B=850`、`C=820`、`D=870`、`E=810` 元/吨。
- **节点基础负荷与链式网络**：
  - 系统典型日基础总负荷恒为 `3,294` MWh/日（峰值 `170` MW）：`n=1` 全部落在 `A`；`n=2` 保持 `A`（`62–108` MW，`2,090` MWh/日）与 `B`（`35–62` MW，`1,204` MWh/日）原比例；`n=3` 按 `(0.45, 0.30, 0.25)`、`n=4` 按 `(0.35, 0.25, 0.22, 0.18)`、`n=5` 按 `(0.30, 0.22, 0.18, 0.16, 0.14)` 精确分配。
  - 链式无损联络线：`n=1` 无线路；`n=2` 为 `A-B`（`±25` MW）；`n>=3` 依次串联 `A-B`（`±30` MW）、`B-C`（`±25` MW）、`C-D`（`±25` MW）、`D-E`（`±20` MW）。
- **发电企业（`power`）资产**（月度总额度 `95,000` MWh，总装机 `400` MW）：
  - `coal_1`（`燃煤_0501`，节点 `A`）：装机 `300` MW，月度额度 `80,000` MWh，二次煤耗系数 `fuel_a=0.06, fuel_b=0.20, fuel_c=0.04` 吨/MWh，碳排成本 `30` 元/MWh，污染成本 `20` 元/MWh，空载成本 `2,400` 元/小时；结算假设实际出力等于日前中标出力。
  - `wind_1`（`风电_3201`，`n>=2` 位于节点 `B`，`n=1` 位于节点 `A`）：装机 `100` MW，月度额度 `15,000` MWh，燃料/环保/空载成本均为 `0`；日前可用出力上限按 96 点预测（`30–50` MW，日合计 `968` MWh）截断，结算按 96 点实际风电出力（`26–46` MW，日合计 `872` MWh，交易前隐藏）核算实时偏差。
- **售电企业（`seller`）资产**（月度总需求 `9,300` MWh，固定零售电价 `420` 元/MWh）：
  - 代理 3 家工业客户：`user_a`（`4,650` MWh/月，典型日 `150` MWh）、`user_b`（`2,790` MWh/月，典型日 `90` MWh）、`user_c`（`1,860` MWh/月，典型日 `60` MWh），96 点典型负荷分别为日总典型曲线（日合计 `300` MWh）的 `0.5 / 0.3 / 0.2` 倍，按活跃节点循环落点（`node_ids[idx % n]`）；每客户输配电价 `delivery_price_yuan_mwh = 50` 元/MWh，实际用电曲线与典型负荷一致（交易前隐藏实际曲线）。
- **确定性对手盘（NPC）**：
  - 集中竞价：峰/平/谷每时段各有 3 家 NPC 卖方与 3 家 NPC 买方（各 2–3 段交叉报价，共 48 笔初始 NPC 申报）。
  - 滚动撮合初始盘口：峰/平/谷每时段买卖盘均含 2 个价档（共 18 笔初始 NPC 挂单），最优买价严格小于最优卖价，且最优买/卖档各有 2 笔委托（`order_count = 2`）。
  - 日前 NPC 机组：每个活跃节点配置 1 台两段式可调火电/燃气机组（装机约为该节点峰值负荷的 2 倍向上取整至 10 MW，前 40% 低价、后 60% 高价），并在风资源节点配置零报价 NPC 风电机组（`n=1` 在 `A`，`n>=2` 在 `B`，`n>=3` 另在 `C` 增配）。

---

## 4. 三阶段出清规则、结算公式与演示真值

### 4.1 三阶段交易与出清算法

1. **月度集中竞价（分时段双边统一出清）**：
   - 同一 `(asset_id, period, segment)`（`segment ∈ {1, 2, 3}`）非撤销有效申报最多 1 条（重复报 `BID_LIMIT`），单资产非撤销申报总量不超过该资产月度额度（超限报 `QUOTA_EXCEEDED`）。
   - 对 `peak`、`flat`、`valley` 各自独立撮合：有效卖单按 `(报价升序, seq 升序)`、有效买单按 `(报价降序, seq 升序)` 逐笔匹配满足 $P_{\text{sell}} \le P_{\text{buy}}$ 的电量；该时段**统一出清价**取最后一笔成交的卖方申报价（无成交则为 `null`），该时段全部成交均按统一出清价结算。
2. **月度滚动撮合（分时段连续挂单与确定性 `tick`）**：
   - 资产分时段额度上限 $\text{limit}_{a,p} = Q_{\text{quota},a} \cdot w_p$；对每个 `(asset_id, period, side)`（买卖两侧独立核算），$\text{used} = \text{集中竞价该侧成交量} + \text{滚动已成交量} + \text{滚动未完成挂单余量}$，可用额度 $= \max(0, \text{limit}_{a,p} - \text{used})$。
   - 新委托按**价格优先、时间优先（`seq` 升序）**与同 `period` 反向挂单即时撮合，成交价取**被动方（`seq` 较小已在簿方）**价格；同一本方主体禁止自成交。
   - `POST /rolling/tick` 将 `step` 加 1，由 `sha256("{scenario_id}:{role}:{node_count}:{step}:...")` 派生确定性伪随机序列（不使用全局随机数）：每时段按确定性概率撤销少量旧 NPC 挂单（绝不撤销玩家挂单），并新增至少 1 买 + 1 卖 NPC 委托执行撮合。
   - 收盘（`close`）前本方须至少提交过 1 笔滚动委托；收盘后全部未完成挂单自动置为 `cancelled`，并按本角色自然方向（发电侧 `sell` 为正、`buy` 为负；售电侧 `buy` 为正、`sell` 为负）汇总各资产净中长期合约 `contract_totals.by_asset`。
3. **日前市场（96 点多节点最小费用最大流与右侧增量节点电价）**：
   - 发电侧对全部本企业机组提交 `0` 至额定容量连续衔接、报价严格递增的 `1–10` 段报价；售电侧对全部代理客户提交 96 点负荷（每点 `0–5000` MW、每客户总和 `> 0`，叠加至客户所属节点基础负荷）。
   - 对 96 个时段独立构造无损运输网络：源点 `S` → 各节点供给段弧（容量=段可用 MW，费用=段报价）与缺供弧（费用=`1500` 元/MWh），链式联络线双向弧（正向容量=`max_mw`、反向容量=`-min_mw`，主费用=`0`、字典序次级跨线权重=`+1` 以消除无损环流与等成本冗余跨区潮流），各节点 → 汇点 `T` 负荷弧（容量=节点需求 MW）。采用 `Decimal` 带势 Dijkstra 连续容量最小费用最大流求得基态目标 $F_{\text{base}}$（单位：$\text{MW}\cdot\text{元/MWh}$），单时段系统调度费用 $= F_{\text{base}} \times 0.25$ 元。
   - 各节点边际电价采用**右侧增量成本法**（$\Delta D = 0.001\text{ MW}$）：对节点 $x$ 将需求增加 $0.001\text{ MW}$ 重新求解得 $F_{x,\varepsilon}$，则
     $$p_{\text{DA},x,i} = \frac{F_{x,\varepsilon,i} - F_{\text{base},i}}{0.001}$$

### 4.2 月度综合结算与三层报表公式

设全月天数 $D = 31$，96 点合约分解权重为 $w_i$（$\sum_{i=1}^{96} w_i = 1$），资产 $a$ 所在节点为 $n(a)$，全月净合约电量为 $Q_{c,a}$、净合约金额为 $C_{c,a}$：

- **电量折算**：每时段合约分解电量 $q_{c,a,i} = Q_{c,a} w_i$，合约分解金额 $c_{c,a,i} = C_{c,a} w_i$；全月日前电量 $Q_{\text{DA},a,i} = q_{\text{DA,mw},a,i} \times 0.25 \times D$，全月实际电量 $Q_{\text{act},a,i} = q_{\text{act,mw},a,i} \times 0.25 \times D$。
- **现货、差价与实时偏差**（满足差价合约恒等式 $\text{spot}_a + \text{difference}_a + \text{rt\_deviation}_a = C_{c,a} + \sum_i (Q_{\text{DA},a,i} - q_{c,a,i}) p_{\text{DA},n(a),i} + \text{rt\_deviation}_a$）：
  $$\text{spot}_a = \sum_{i=1}^{96} Q_{\text{DA},a,i}\, p_{\text{DA},n(a),i}, \quad \text{difference}_a = C_{c,a} - \sum_{i=1}^{96} q_{c,a,i}\, p_{\text{DA},n(a),i}, \quad \text{rt\_deviation}_a = \sum_{i=1}^{96} \left(Q_{\text{act},a,i} - Q_{\text{DA},a,i}\right) p_{\text{RT},i}$$
- **发电企业（`power`）收支**：
  - 负载率 $r_{a,i} = \text{clamp}(q_{\text{act,mw},a,i} / P_{\text{cap},a}, 0, 1)$，单位煤耗 $\text{rate}_{a,i} = a_f r_{a,i}^2 + b_f r_{a,i} + c_f$（吨/MWh）。
  - $\text{fuel\_cost}_a = \sum_i Q_{\text{act},a,i} \cdot \text{rate}_{a,i} \cdot P_{\text{fuel},n(a)}$，$\text{environment\_cost}_a = \sum_i Q_{\text{act},a,i} (c_{\text{co2},a} + c_{\text{poll},a})$，$\text{no\_load\_cost}_a = c_{\text{noload},a} \times 24 \times D$。
  - $\text{总收入} = \sum_a (\text{spot}_a + \text{difference}_a + \text{rt\_deviation}_a)$，$\text{总成本} = \sum_a (\text{fuel\_cost}_a + \text{environment\_cost}_a + \text{no\_load\_cost}_a)$。
- **售电企业（`seller`）收支**：
  - $\text{retail\_income}_a = \sum_i Q_{\text{act},a,i} P_{\text{retail}}$，$\text{delivery\_income}_a = \sum_i Q_{\text{act},a,i} P_{\text{deliv},a}$，$\text{delivery\_cost}_a = \sum_i Q_{\text{DA},a,i} P_{\text{deliv},a}$。
  - $\text{总收入} = \sum_a (\text{retail\_income}_a + \text{delivery\_income}_a)$，$\text{总成本} = \sum_a (\text{spot}_a + \text{difference}_a + \text{rt\_deviation}_a + \text{delivery\_cost}_a)$。
- **利润与分层报表**：$\text{profit} = \text{总收入} - \text{总成本}$，$\text{unit\_profit} = \text{profit} / \sum_a \sum_i Q_{\text{act},a,i}$（实际电量为 0 时取 `0.00`）。`reports.monthly` 为全月 `31` 天公司与资产汇总（`total` 与 `components` 完全一致），`reports.daily` 为典型日单日汇总（全月除以 `31`），`reports.hourly` 为典型日 96 个 15 分钟时段单日明细。

### 4.3 `powerkit sim-demo` 标准演示核对表

默认 `node_count = 2` 下，`sim-demo` 自动执行每资产每时段 3 段集中竞价申报、3 笔跨时段滚动挂单 + 3 轮 `tick` 收盘、96 点日前申报出清与结算重算：

| 指标 | 发电企业演示（`--role power --nodes 2`） | 售电企业演示（`--role seller --nodes 2`） |
| --- | --- | --- |
| 集中竞价出清价（峰/平/谷） | `360` / `300` / `230` 元/MWh | `385` / `325` / `255` 元/MWh |
| 集中竞价本方成交 | `14,400` MWh / `4,272,000` 元（均价 `296.6667`） | `2,400` MWh / `772,000` 元（均价 `321.6667`） |
| 滚动撮合本方成交（3 轮后收盘） | `3,800` MWh / `1,250,000` 元（3 笔，均价 `328.9474`） | `650` MWh / `222,000` 元（3 笔，均价 `341.5385`） |
| 累计月度净合约 | `18,200` MWh / `5,522,000.00` 元 | `3,050` MWh / `994,000.00` 元 |
| 日前典型日中标/申报与节点均价 | 中标 `2,638` MWh/日（`coal_1` `1,801` + `wind_1` `837`；均价 `A: 240, B: 140`） | 申报 `300` MWh/日（`150/90/60`；均价 `A: 308.75, B: 308.75`） |
| 全月总实际电量 | `82,863` MWh | `9,300` MWh |
| 现货 / 差价 / 实时偏差（元） | `17,283,120.00` / `+1,407,439.97` / `-76,725.00` | `2,919,890.00` / `+36,401.67` / `0.00` |
| 成本或零售输配明细（元） | 燃料 `4,514,389.91` + 环保 `2,791,550.00` + 空载 `1,785,600.00` | 零售 `3,906,000.00` + 输配代收 `465,000.00`；输配代付 `465,000.00` |
| 总收入 / 总成本（元） | `18,613,834.97` / `9,091,539.91` | `4,371,000.00` / `3,421,291.67` |
| **月度净利润 / 度电利润** | **`9,522,295.06` 元 / `114.92` 元/MWh** | **`949,708.33` 元 / `102.12` 元/MWh** |

不同节点规模下的 `sim-demo` 结算对照：

| 节点数 `--nodes` | `power` 全月实际电量 (MWh) | `power` 月度利润 (元) | `power` 度电利润 (元/MWh) | `seller` 全月实际电量 (MWh) | `seller` 月度利润 (元) | `seller` 度电利润 (元/MWh) |
| :---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `1` | `78,802` | `11,098,357.44` | `140.84` | `9,300` | `1,031,791.67` | `110.95` |
| `2` | `82,863` | `9,522,295.06` | `114.92` | `9,300` | `949,708.33` | `102.12` |
| `3` | `69,328.4` | `9,227,129.17` | `133.09` | `9,300` | `1,018,562.50` | `109.52` |
| `5` | `49,076.72` | `7,365,870.71` | `150.09` | `9,300` | `974,945.50` | `104.83` |

---

## 5. HTTP API 与 CLI 子命令参考

### 5.1 HTTP 接口（共 20 个路由，挂载于 `/api/v1/sim/...`）

所有接口均校验同源请求头与未知字段/查询参数；数值字段仅接受十进制字符串或整数（严格拒绝浮点数与布尔值，`node_count` 与 `segment` 必须为整数）。

| 方法 | 路径 | 用途 |
| :---: | --- | --- |
| `GET` | `/api/v1/sim/scenarios` | 列出内置仿真场景、节点范围（`1–5`）与角色摘要（只读，不触发建库） |
| `GET` | `/api/v1/sim/sessions` | 按创建时间倒序列出本地仿真场次记录（含 `node_count`、`readonly`） |
| `POST` | `/api/v1/sim/sessions` | 创建新场次 `{"scenario_id", "role", "node_count"?}`（`node_count` 默认 `2`），返回 `201` |
| `GET` | `/api/v1/sim/sessions/{session_id}` | 查询场次概况、节点列表、阶段状态、净合约快照、`readonly` 与 `settlement_ready` |
| `GET` | `/api/v1/sim/sessions/{session_id}/assets` | 查询当前场次角色的机组成本参数或代理客户 96 点典型负荷与输配电价视图 |
| `GET` | `/api/v1/sim/sessions/{session_id}/market` | 查询多节点 96 点预测曲线、峰平谷权重、链式联络线限额与节点燃料价格 |
| `GET` | `/api/v1/sim/sessions/{session_id}/central` | 查询集中竞价分资产额度、申报/撤销/已成交记录、持仓统计与分时段出清结果 |
| `POST` | `/api/v1/sim/sessions/{session_id}/central/bids` | 提交集中竞价分段申报 `{"asset_id", "period", "segment", "quantity_mwh", "price_yuan_mwh"}` |
| `POST` | `/api/v1/sim/sessions/{session_id}/central/bids/{bid_id}/cancel` | 撤销未出清的本方集中竞价申报 |
| `POST` | `/api/v1/sim/sessions/{session_id}/central/clear` | 执行峰平谷集中竞价统一出清并解锁月度滚动撮合 |
| `GET` | `/api/v1/sim/sessions/{session_id}/rolling` | 查询滚动撮合分时段/方向额度、买卖盘口（含包数）、行情图表、96 点分解曲线与记录 |
| `POST` | `/api/v1/sim/sessions/{session_id}/rolling/orders` | 提交滚动撮合限价单 `{"asset_id", "period", "direction", "quantity_mwh", "price_yuan_mwh"}` |
| `POST` | `/api/v1/sim/sessions/{session_id}/rolling/orders/{order_id}/cancel` | 撤销挂单或部分成交的本方滚动委托剩余电量 |
| `POST` | `/api/v1/sim/sessions/{session_id}/rolling/tick` | 推进一轮 `sha256` 确定性滚动行情并执行全簿撮合（请求体 `{}`） |
| `POST` | `/api/v1/sim/sessions/{session_id}/rolling/close` | 结束月度滚动撮合、撤销全部未完成挂单并解锁日前交易 |
| `GET` | `/api/v1/sim/sessions/{session_id}/day-ahead` | 查询日前 96 点申报要求、已保存申报与多节点 96 点出清结果 |
| `POST` | `/api/v1/sim/sessions/{session_id}/day-ahead/submit` | 提交或覆盖日前申报（发电侧 `{"units": [...]}`，售电侧 `{"customers": [...]}`） |
| `POST` | `/api/v1/sim/sessions/{session_id}/day-ahead/clear` | 执行日前 96 点多节点最小费用流出清并解锁结算报告 |
| `GET` | `/api/v1/sim/sessions/{session_id}/settlement` | 获取月度综合结算报告与月/日/96 时段报表（未出清返回 `409 SETTLEMENT_NOT_READY`） |
| `POST` | `/api/v1/sim/sessions/{session_id}/settlement/calculate` | 幂等重新计算并持久化月度综合结算报告快照（请求体 `{}`，日前出清后可用） |

### 5.2 CLI 子命令（共 17 个 `powerkit sim-*` 命令）

所有命令均支持 `--json` 输出单行 JSON。

| 子命令 | 用途 |
| --- | --- |
| `powerkit sim-scenarios [--json]` | 列出内置交易仿真场景与节点数范围（不建库） |
| `powerkit sim-sessions [--json]` | 列出本地已创建的仿真场次（含节点数与只读状态） |
| `powerkit sim-start --scenario <id> --role power\|seller [--nodes 1..5] [--json]` | 创建新的交易仿真场次（默认 `--nodes 2`） |
| `powerkit sim-show <session_id> [--json]` | 查看指定仿真场次概况、节点数与阶段状态 |
| `powerkit sim-view <session_id> --view assets\|market\|central\|rolling\|day-ahead\|settlement [--json]` | 查看指定场次的分阶段详情视图 |
| `powerkit sim-central-bid <session_id> --asset <id> --period peak\|flat\|valley --segment 1..3 --quantity <mwh> --price <yuan> [--json]` | 提交月度集中竞价分段申报 |
| `powerkit sim-central-cancel <session_id> --bid <bid_id> [--json]` | 撤销月度集中竞价申报 |
| `powerkit sim-central-clear <session_id> [--json]` | 执行月度集中竞价分时段统一出清 |
| `powerkit sim-rolling-order <session_id> --asset <id> --period peak\|flat\|valley --direction sell\|buy --quantity <mwh> --price <yuan> [--json]` | 提交月度滚动撮合挂单 |
| `powerkit sim-rolling-cancel <session_id> --order <order_id> [--json]` | 撤销月度滚动撮合挂单 |
| `powerkit sim-rolling-tick <session_id> [--json]` | 推进一轮确定性滚动撮合行情 |
| `powerkit sim-rolling-close <session_id> [--json]` | 结束月度滚动撮合阶段 |
| `powerkit sim-day-ahead-submit <session_id> --input <path.json> [--json]` | 从 UTF-8 JSON 文件提交 96 点日前申报（`units` 或 `customers`） |
| `powerkit sim-day-ahead-clear <session_id> [--json]` | 执行日前市场多节点 96 点最小费用流出清 |
| `powerkit sim-settlement <session_id> [--json]` | 查看月度综合结算报告与月/日/96 时段报表 |
| `powerkit sim-settlement-calc <session_id> [--json]` | 重新计算并保存月度综合结算报告快照 |
| `powerkit sim-demo [--role power\|seller] [--nodes 1..5] [--json]` | 一键创建场次并跑完三阶段演示（默认 `--role power --nodes 2`） |

---

## 6. SQLite v3 存储与升级备份说明

- **Schema 版本不变**：v2 仿真状态（含 `node_count`、峰平谷集中/滚动记录、96 点多节点日前结果及结算快照）均保存在 `$POWER_HOME/power.sqlite3` 的 `sim_sessions.state_json` 中，数据库 `PRAGMA user_version` 保持 **`3`**（导入元数据契约与 `/api/v1/health` 的 `schema_version` 仍为 `1`）。
- **自动备份与平滑迁移**：首次打开旧版数据库（v1 或 v2）执行读写初始化时，存储层先在同一目录生成 `power.sqlite3.bak-v1-<UTC时间戳>` 或 `power.sqlite3.bak-v2-<UTC时间戳>` 备份，再在同一事务中迁移至 v3。回退步骤见 [QUICKSTART.md](./QUICKSTART.md)。

---

## 7. 边界与使用限制

- **单机离线确定性练习**：仅在本机运行并与内置确定性合成 NPC 交互，无账户登录、不连接任何外部交易平台、不联网。
- **不设考试计时与次数上限**：`attempt_no` 仅记录同一场景在本机的练习序号；已完成场次进入历史只读模式，不可修改已结束的交易阶段，但允许基于已锁定的出清状态幂等重算结算报告。
- **物理与结算简化边界**：模型已纳入发电侧二次煤耗、碳排与污染成本、热电空载成本以及售电侧零售与输配代收/代付、差价合约 96 点分解与实时偏差，但不模拟年度/多月交易、实时市场分段报价出清、机组启停组合（UC）与爬坡约束，亦未纳入政府性基金及附加、辅助服务分摊及双细则偏差考核系数。
- **边际电价口径**：日前各节点电价采用无损链式运输网络最小费用最大流下的右侧增量成本法（$\Delta D = 0.001\text{ MW}$）教学测算，在分段拐点或阻塞边界处可能与交流/直流潮流（PTDF）线性规划对偶价存在差异，仅供教学理解使用。
