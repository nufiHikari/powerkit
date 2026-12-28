# PowerDesk（`powerkit`）模型与数学规格书

本页列出复盘、比较、单价检查、组合汇总、预测回测和教学实验的计算口径与手算样例。实现见 [engine](../../powerkit/engine/)。金额汇总采用 `Decimal`。

---

## 1. 教学模型边界与未覆盖费用

`same_point_demo_v1` 与 `energy_check_v1` 均为教学演示模型，以下真实市场费项明确**不在计算范围内**（任何界面、接口与报告均须显式列示）：

- 零售收入（不得将节省的购电成本直接表述为交易利润）
- 输配电价
- 税费
- 辅助服务费用
- 市场分摊与偏差考核罚款（“实时偏差费用”是带符号的电能量交易金额，不等同于考核罚款）
- 追退补费用
- 复杂差价合约

---

## 2. 复盘模型 `same_point_demo_v1`（`review`）

### 2.1 假设与公式

售电侧购入为正；所有电量、电价已统一换算至同一时段、同一结算点、`MWh` 与 `CNY/MWh`。

| 符号 | 字段名 | 含义 |
| --- | --- | --- |
| $Q_c, P_c$ | `q_contract, p_contract` | 合约电量与价格 |
| $Q_d, P_d$ | `q_da, p_da` | 日前总量与日前电价 |
| $Q_a, P_r$ | `q_actual, p_rt` | 实际用电量与实时电价 |

单时段核心计算（`powerkit/engine/settlement.py:settle_slot`）：

```text
contract_cost     = Qc * Pc
da_adjust_mwh     = Qd - Qc
da_adjust_cost    = da_adjust_mwh * Pd
rt_deviation_mwh  = Qa - Qd
rt_deviation_cost = rt_deviation_mwh * Pr
total_cost        = contract_cost + da_adjust_cost + rt_deviation_cost

ref_cost          = Qc * Pc + (Qa - Qc) * Pd
spread_effect     = total_cost - ref_cost = (Qa - Qd) * (Pr - Pd)
```

- **反事实参考成本 `ref_cost`**：假设实际用电在日前全部覆盖，且价格不受自身行为影响。
- **价差效应 `spread_effect`**：正值表示相对日前全覆盖**多花**，负值表示**少花**；严禁取绝对值抹掉方向。
- **运行时断言（每时段必过）**：
  1. `Qc + da_adjust_mwh + rt_deviation_mwh == Qa`
  2. `total_cost - ref_cost == spread_effect`
  3. `spread_effect == (Qa - Qd) * (Pr - Pd)`

### 2.2 日汇总、均价与排行规则

- **可加量求和**：对全部规范时段先求和（内部不按时段舍入），再于展示层按 `ROUND_HALF_UP` 四舍五入到分（如四个 `0.005` 元合计必须精确显示 `0.02` 元）。
- **日均购电成本**：
  $$\text{avg\_cost} = \frac{\sum \text{total\_cost}}{\sum Q_a} \quad (\sum Q_a = 0 \text{ 时返回 } \texttt{null})$$
  展示层保留 4 位小数（`review24` 为 `351.4403` 元/MWh）。
- **异常排行**：
  - `top_spread`：筛选 `spread_effect != 0`，按 `(|spread_effect| 降序, slot 升序)` 取前 3。全部为零时返回 `[]`。
  - `top_volume`：筛选 `rt_deviation_mwh != 0`，按 `(|rt_deviation_mwh| 降序, slot 升序)` 取前 3（不能混称为亏损排行）。
- **粒度聚合禁令**：若图表将 96 点聚合为 24 小时展示，必须**先逐 15 分钟计算金额再求和**；**严禁**先对四个价格简单平均再乘总电量。

### 2.3 七个单时段手算真值表

以下各行独立，均取 `Qc = 10 MWh, Pc = 350 元/MWh, Pd = 400 元/MWh`（单位：MWh、元/MWh、元）：

| 情形 | `Qd` | `Qa` | `Pr` | 合约费用 | 日前调整 | 实时偏差费用 | 总成本 | 参考成本 | 价差效应 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 实时补买 | 12 | 13 | 600 | 3500 | 800 | 600 | 4900 | 4700 | +200 |
| 用电少于日前 | 12 | 11 | 600 | 3500 | 800 | -600 | 3700 | 3900 | -200 |
| 零偏差 | 12 | 12 | 950 | 3500 | 800 | 0 | 4300 | 4300 | 0 |
| 零价差 | 12 | 13 | 400 | 3500 | 800 | 400 | 4700 | 4700 | 0 |
| 负价补买 | 12 | 13 | -50 | 3500 | 800 | -50 | 4250 | 4700 | -450 |
| 负价且用电偏少 | 12 | 11 | -50 | 3500 | 800 | 50 | 4350 | 3900 | +450 |
| 日前减持 | 8 | 9 | 600 | 3500 | -800 | 600 | 3300 | 3100 | +200 |

---

## 3. 事前方案 A/B 比较模型 `same_point_demo_v1`（`compare`）

复用 `settle_slot`，分别将 `Qd` 替换为方案 A（`q_da_a`）与方案 B（`q_da_b`）的日前申报总量，假设均按计划成交（不模拟出清概率、申报限价或市场资质）。

### 3.1 情景参数约束

```json
{
  "scenarios": [
    {"id": "base", "load_factor": "1", "da_shift": "0", "rt_shift": "0"},
    {"id": "low_rt", "load_factor": "1", "da_shift": "0", "rt_shift": "-400"}
  ]
}
```

- `params` 仅允许 `scenarios` 键。
- 情景数量 `1..20`，`id` 唯一（正则 `^[\w\-]{1,32}$`），**必须包含 `"base"`** 且 `base` 的参数值不可改（`load_factor=1, da_shift=0, rt_shift=0`）。
- 数值仅接受十进制字符串或整数（拒绝布尔值与浮点数）；`load_factor >= 0`，`da_shift` / `rt_shift` 单位为 `CNY/MWh`（允许负值）。

### 3.2 情景冲击与恒等式

对每个时段：

$$Q_a = q_{\text{forecast}} \times \text{load\_factor},\quad P_d = p_{\text{da\_est}} + \text{da\_shift},\quad P_r = p_{\text{rt\_est}} + \text{rt\_shift}$$

两方案共享相同合约、负荷与价格冲击：
- `delta_b_minus_a = cost_b - cost_a`（负值表示方案 B 更省成本）
- **代数恒等式**（每时段与合计均成立）：
  $$\text{cost}_B - \text{cost}_A = (Q_{d,B} - Q_{d,A}) \times (P_d - P_r)$$
- **成本优势翻转点**：当 $Q_{d,B} \neq Q_{d,A}$ 时，优势在 $P_r = P_d$ 两侧发生翻转（`plan24` 中 `base` 情景 $P_r=600>400$ 时 B 省 200 元；`low_rt` 情景 $P_r=200<400$ 时 B 贵 200 元）。
- **敞口指标**（不代表亏损）：
  - 净缺口：`net = Σ(Qa - Qd)`（正值表示平均买少了）
  - 绝对敞口：`abs = Σ|Qa - Qd|`
- **`worst_by_plan`**：不主观赋概率，仅在所列有限情景中取各自最大成本及对应 `scenario_id`。

---

## 4. GridCheck 单价金额检查 `energy_check_v1`（`check`）

对每个合法时段计算（`powerkit/engine/settlement.py:check_series`）：

$$\text{energy\_mwh} = \begin{cases} \text{avg\_load\_mw} \times (\text{interval\_min}/60), & \text{输入为 MW/kW} \\ \text{规范化电量}, & \text{输入为 MWh/kWh} \end{cases}$$

$$\text{amount} = \text{energy\_mwh} \times \text{price}$$

按 `series_id`（节点）独立汇总 `total_mwh` 与 `total_amount`，**绝不推断合约费用、日前调整、实时偏差或省级公式**，输出固定提示 `"单价金额检查，合约信息不足"`。

### 内置 5 组全天合成样例核对表（交付日 `2026-12-20`，周日）

| 样例 | 构造说明 | 预期验收值 |
| --- | --- | --- |
| `review24` | 其余 23 行 `slot,10,350,10,400,10,400`；第 19 行 `19,10,350,12,400,13,600` | 合约 `240` / 日前 `242` / 实际 `243` MWh；合约 `84,000`、日前 `800`、实时 `600`、总成本 **`85,400`**、参考 **`85,200`**、价差 **`+200`**、均价 `351.4403`；`top_spread` 第 `19` 时段（源行 `20`） |
| `review96` | 将 `review24` 每小时拆为 4 个 15 分钟时段，电量 ÷ 4，价格不变 | 日汇总与 `review24` 完全一致；第 `73–76` 点各价差 `+50` |
| `plan24` | 其余 23 行 `slot,10,350,10,10,10,400,400`；第 19 行 `19,10,350,13,12,13,400,600`；配 `params.json` | `base`: A **`85,400`**、B **`85,200`**、B−A **`−200`**；`low_rt`: A **`85,000`**、B **`85,200`**、B−A **`+200`**；A 绝对敞口 `1` MWh、B 为 `0` |
| `broken96` | 基于 `review96` 删除第 35 时段并重复第 18 时段（仍 96 行） | `invalid`：`DUPLICATE_SLOT` 18（行 `19, 97`）与 `MISSING_SLOT` 35；不可计算 |
| `grid96` | 节点A 96 点（15 min 终点标签），常量 `100 MW`、`300 元/MWh` | 每点 `25 MWh / 7,500 元`；全天 **`2,400 MWh / 720,000.00 元`** |

---

## 5. 扩展模型与适用范围

### 5.1 多日与月度组合汇总（P5.1）

对同一 `(market, portfolio_id, price_point, interval_min, model_id)` 区间 `[start_date, end_date]` 内选定的有效日快照集合 $D$：

- `total_cost = Σ_{d ∈ D} total_cost_d`（`Decimal` 累加）
- `weighted_avg_cost = (Σ total_cost_d) / (Σ q_actual_d)`（**严禁**对每日均价做算术平均；总实际电量为 0 时为 `null`）
- `coverage_ratio = |D| / |expected_dates|`；缺失日期列表 `missing_dates = expected_dates \ D`，**严禁补零**。

### 5.2 负荷预测 7 日基线与滚动回测（P5.4）

给定决策截止时间 `cutoff`，仅使用 `available_at <= cutoff` 且交付日早于目标日的前 7 个有效日同时段实际负荷（缺日不补零）：

$$\text{MAE} = \frac{1}{M}\sum_{i=1}^{M} |\hat{Q}_i - Q_i|, \qquad \text{WAPE} = \frac{\sum_{i=1}^{M} |\hat{Q}_i - Q_i|}{\sum_{i=1}^{M} |Q_i|} \quad (\sum |Q_i| = 0 \text{ 时为 } \texttt{null})$$

默认取均值，可选中位数。历史不足七个有效日时返回 `insufficient_history`。滚动回测逐日推进截止时间，评分使用 `evaluation_at` 时可见的实际版本。仅统计有预测且有实际的时段，未覆盖日期保留状态。无可评分时段时三个指标均为 `null`。

固定合约和实际用电量，以预测值替代日前申报量，成本变化为 `Σ (q_forecast − q_da) × (p_da − p_rt)`，正值表示成本增加。

### 5.3 双区域单小时无损联络线出清（P5.3，对齐 GridLearn）

- 设联络线潮流 $f \in [\max(-L, -D_A),\; \min(L, D_B)]$（A→B 为正）。
- 各区等效需求：$\tilde{D}_A = D_A + f$，$\tilde{D}_B = D_B - f$。
- 各区成本函数 $C_z(\tilde{D}_z)$ 按报价升序分配机组出力，缺供按惩罚单价 $10,000$ 元/MWh 计。
- 全局最优点必位于候选集 $\{f_{\min}, f_{\max}, \text{clamp}(0, f_{\min}, f_{\max})\}$ 与各区机组累计容量转折点对应的 $f$ 中；枚举求最小值（同成本取 $|f|$ 最小）。
- 右侧增量价：$p_z = \bigl(C^*(\text{load}_z + \varepsilon) - C^*\bigr) / \varepsilon$，其中 $\varepsilon = 0.001$ MW。

### 5.4 储能离散能量动态规划（P5.3）

对时段 $t = 1..N$（时长 $\Delta t$ 小时）、充放电平均功率 $c_t, d_t \ge 0$ MW、内部可用能量 $E_t$ MWh：

- 状态转移：$E_t = E_{t-1} + \eta_c c_t \Delta t - d_t \Delta t / \eta_d$（$0 < \eta_c, \eta_d \le 1$）
- 约束：$0 \le c_t, d_t \le P_{\max}$；$c_t \cdot d_t = 0$（互斥）；$E_{\min} \le E_t \le E_{\max}$；$E_0 = E_{\text{init}}$，终态 $E_N$ 默认为初态，可指定 `terminal_mwh`
- 目标：$\max \sum_{t=1}^{N} [(d_t - c_t) p_t - d_t \cdot c_{\text{wear}}] \Delta t$
- 离散状态网格步长 $\Delta E$ 显式输出，**严禁因舍入误差凭空创造能量**；最优净额仅对同一离散网格可行策略成立。

### 5.5 省级规则适用性契约（P5.4，`ProvincialRule`）

每条省级规则必须完整提供全部 **11 个必填字段**：`market`、`participant_role`、`product`、`point_type`、`granularity`、`valid_from`、`valid_to`、`document_url`、`clause`、`verified_at`、`rule_version`。按交付日执行**左闭右开区间匹配 `[valid_from, valid_to)`**；缺失、重叠、粒度或结算点不匹配时统一抛出 `RULE_UNVERIFIED`（HTTP `409`）。

当前江苏插件为 `experimental`，无已核验条款。`rule-check` 只查询适用性，不能据此生成正式结算账单。
