# 快速数据清洗

在首页或导航栏打开「快速数据清洗」。在校验失败的批次中也可以点击「去快速清洗修复」，直接载入已保存的原始行。清洗和预览在本机完成，不覆盖源文件。页面离开后方案不会自动保存，请先下载方案。

## 从示例到复盘

1. 点击「体验 96 点修复」。样例里第 18 时段完全重复，第 35 时段缺失。样例默认删除完全重复行，对缺口做线性插值。
2. 在「变更与告警」核对每个字段的原值、结果和处理方式。选择「只看变更行」查看补齐行，或在「曲线对照」选择实时电价。插值是估算值。
3. 点击「导入工作台」再「开始复盘」。样例得到实际用电 243 MWh、购电成本 85,400 元。已有相同批次时沿用工作台的去重机制。

## 使用自己的数据

- 支持 UTF-8、带 BOM 的 UTF-8、GB18030 / GBK 编码的 CSV、TSV 和 XLSX。可指定从 1 开始的表头行与工作表。自动定位在前 30 行查找不同非空值最多的一行，识别有误时填写表头行并重新识别。公式不执行，公式单元格按未计算处理。
- 单文件最多 8 MiB，工作簿解压后最多 32 MiB，表格上限 5 万数据行、256 列、50 万格。上传请求另受 12 MiB JSON 限制。
- 通用表可以直接下载。要进入工作台，选择交易复盘、日前比较或节点量价检查，确认目标列映射、输入时间标签、交付日、单位及市场。自动识别的粒度只是建议。节点量价输出平均负荷 MW 和结算价格元/MWh，复盘与比较使用 MWh、元/MWh。请按单个交付日导入。
- 自有文件默认保留缺失值。检查后可改用线性插值、向前或向后填充、均值、中位数、常数或删行。线性插值只处理两端都有已知值的缺口。节点表按交易日、节点分组。默认只合并完全重复的输出行，冲突时段可选保留首末行、均值或中位数。异常检测默认按 IQR 标记，不改变负价。选择截断、插值或删除会影响被判异常的负价。
- 在结果下展开元数据编辑器，补齐实际市场、组合、价格点、交付日、可得时间等必填值并重新校验。事前比较还需填写 as_of。只允许校验通过的标准表入库。附加派生列的结果仅供下载。
- 预览最多 200 行、500 条审计记录。Excel 提供结果和审计两个工作表，单元格以文本写入以保留原始精度和编号。审计含方案参数。CSV 保留字段文本，若有公式样式的外部内容，优先使用 XLSX。

## 命令行

```bash
powerkit clean-inspect --sample dirty96 --json
powerkit clean --sample broken96 --dry-run
powerkit clean --sample broken96 --out fixed.xlsx --report audit.json
powerkit clean --sample broken96 --ingest
powerkit clean input.tsv --preset general --out cleaned.csv
powerkit clean input.xlsx --sheet 数据 --header 3 --recipe recipe.json --meta meta.json --ingest
```

输出路径需尚不存在。可指定 --format csv 或 --format xlsx。--dry-run 不写结果也不入库。--report 保存完整审计以及结果预览，--json 将结构化结果输出到标准输出。

下例按 15 分钟将平均功率 MW 转为 MWh，并保留实时价格缺口。映射使用目标名指向原列名。通用表可通过 numeric 指定数值列、keys 指定去重键。units 支持 kWh、kW、MW 和元/kWh，转换目标分别为 MWh 或元/MWh。派生列 price_gap 表示实时价减日前价，is_negative 按实时价判断。

```json
{
  "preset": "review_v1",
  "interval": 15,
  "label": "end",
  "mapping": {"q_actual": "平均实际功率"},
  "units": {"q_actual": "MW"},
  "dedup": "exact",
  "fill": "linear",
  "fills": {"p_rt": "keep"},
  "outlier": "iqr",
  "action": "mark"
}
```

## HTTP 接口

GET /api/v1/clean/presets 返回预设名称及默认方案。POST /api/v1/clean/inspect、preview、export、import 共用 JSON 请求体。source 支持 sample、dataset_id 或 name 与 Base64 编码的 data，文件可附 sheet 和 header。preview 输出标准化 recipe 与 meta，可连同 source 提交给 export 或 import。export 还接受 format，返回文件字节。

```json
{"source":{"sample":"broken96"},"recipe":{"preset":"review_v1","fill":"linear"}}
```

当前版本不做跨粒度重采样、多日自动拆批、行情库写入或自定义方案库持久化。
