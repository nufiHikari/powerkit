# power-kit 数据源接口开发文档

> **文档版本**：v1.0  
> **适用对象**：`power-kit` 核心开发者、量化策略与电力数据分析模块  
> **设计目标**：建立一套面向中国电力市场（以广东、山东、山西等现货省份为核心）的标准化数据采集、清洗、对齐与存储接口规范，支撑后续的电价预测、负电价预警、储能套利优化与自动化复盘。

---

## 1. 系统定位与参考架构

`power-kit` 采用“**轻量级本地数据管线 + 模块化策略引擎**”的分层架构，核心工程设计参考以下成熟开源项目与工具集：

### 1.1 国内垂类参考项目（业务逻辑与工程规范）
* **`Dyuovo/china-power-market-agent`**：参考其“治理-执行”分层架构、本地 `SQLite` 任务账本、数据来源与日期自审校验清单（Self-Audit Checklist），以及 31 省市场画像数据结构。
* **`ronaldowzy/price_forecast`**：参考其针对山东现货 15 分钟实时电价的特征工程管线，重点复用**负电价识别**、**价格尖峰（Spike）捕捉**、**抽蓄运行特征**与**净负荷分析**逻辑。
* **`roinli/govpp-cloud`**：作为后续扩展虚拟电厂（VPP）与负荷聚合侧（DL/T 645、IEC 104、MQTT、Modbus）规约接入的参考实现。

### 1.2 国际开源底层工具集（算法与接口范式）
| 模块层次 | 选型 / 参考库 | 在 `power-kit` 中的定位 |
| :--- | :--- | :--- |
| **数据接口范式** | `gridstatus` / `entsoe-py` | 借鉴其跨区域（ISO/RTO）统一 Schema 与标准化 Adapter 封装模式 |
| **电价预测基线** | `epftoolbox` (LEAR / DNN) | 提供可复现的统计检验（DM 检验）与 MAE / sMAPE / MASE 评估基准 |
| **优化求解引擎** | `Pyomo` + `HiGHS` | 轻量级开源求解组合，用于储能套利（含负电价充电与期末 SOC 约束）及中长期-现货组合优化 |
| **电网与出清仿真** | `PyPSA` / `Sienna` / `AMIRIS` | 进阶扩展备选，用于节点电价（LMP）复现、机组组合（UC）及多智能体博弈仿真 |
| **VPP 与调度引擎** | `FlexMeasures` / `OpenEMS` | 进阶扩展备选，用于不确定性预测下的灵活负荷调度与 OpenADR 联动 |

---

## 2. 数据源清单与接入分级

按照《电力市场信息披露基本规则》，`power-kit` 优先面向**无需企业 U-Key 即可获取的公众信息与开源/第三方聚合源**，同时预留商业量化 API 的扩展槽位。

### 2.1 开源与学术历史数据集（冷启动与回测基座）
| 数据源名称 | 获取入口 / 标识 | 核心字段与颗粒度 | 接入方式 |
| :--- | :--- | :--- | :--- |
| **中国现货 96 点样本库** | GitHub: `24447808721/Electricity-market-games-and-price-predictions` | 15 分钟粒度（96 点/日）、区域总负荷（MW）、出清电价（CNY/MWh） | `LocalCSVAdapter` |
| **山东现货 15 分钟管线** | GitHub: `ronaldowzy/price_forecast` | 山东实时电价、净负荷与尖峰/负电价特征 | `LocalCSVAdapter` |
| **中国日前电价多源基准** | Zenodo: `DOI: 10.5281/zenodo.20698386` | 2023.06–2026.06 多源日前电价及溯源校验（需提交研究用途申请） | `LocalCSVAdapter` |
| **数据科学社区样本** | 和鲸社区（Heywhale）/ 世界科学智能大赛 | 脱敏省级负荷、风电出力、29 省电价与 ECMWF 气象联动样本 | `LocalCSVAdapter` |

### 2.2 垂直数据聚合平台与商业 API（生产与跨省对比）
| 平台名称 | 官网 / 渠道 | 核心覆盖内容 | 接入方式 |
| :--- | :--- | :--- | :--- |
| **智电 DC** | `energydc.cn` | 全国各省历史分时电价、工商业代理购电价表及政策档案（支持 Excel/CSV/JSON 导出） | `ZhidianDCAdapter` (文件导入/解析) |
| **电查查** | `dianchacha.cn` | 山西、山东、广东等省份日前/实时出清均价、行情与政策 | `WebScraperAdapter` / 人工校核 |
| **兰木达** | 兰木达电力现货（公众号/数据服务） | 广东及南方五省区、山东、山西现货周/月均价、煤电容量补贴与尖峰复盘 | `ManualImportAdapter` |
| **澄脉数据 / LXE-Data** | `cmaipower.com` / `lxeai.com` | 现货日前/实时电价、用电负荷、负荷边界条件、节点电价（商业订阅） | `RestAPIAdapter` (预留 Token 鉴权) |

### 2.3 官方权威公众信息源（校验基准）
* **省级交易平台公众区 & App**：国网系“e-交易”App 及各省交易门户、南网系广东电力交易系统（月度集中竞价成交价、代理购电公告、市场月报）。
* **宏观统计与年报**：国家能源局年度《中国电力市场发展报告》、电力网数据频道（`chinapower.com.cn`）月度/季度发用电量与装机结构。

### 2.4 外部边界条件特征源（核心预测因子）
由于现货电价高度受制于净负荷平衡：
$$\text{Net Load}_t = \text{Total Load}_t - \text{Renewable Output}_t$$
在缺乏实时新能源出力披露时，`power-kit` 必须接入免费外部气象与宏观边界作为代理特征：
* **气象再分析与预报 API**：`Open-Meteo API` / `ECMWF Open Data`。按目标省份主要负荷中心及风光基地经纬度（如广东珠三角、山东鲁北/半岛），拉取小时级**气温、相对湿度、降雨量、100m 风速、短波辐射**。
* **燃料与交易日历**：秦皇岛动力煤价指数、中国法定节假日与工业停工日历（区分工作日、周末、节假日节律）。

---

## 3. 统一数据模型与 SQLite 表结构（Schema）

所有数据源经适配器清洗后，必须映射至统一的本地 `SQLite`（或时序库）表结构。时间轴统一采用东八区（`Asia/Shanghai`），以 **15 分钟（每日 96 点，`point_id` $\in [1, 96]$）** 为最高精度标准。

### 3.1 现货电价与负荷主表 (`market_spot_prices`)
| 字段名 | 类型 | 约束 / 说明 |
| :--- | :--- | :--- |
| `province` | `TEXT` | 省份标准编码（如 `GD`, `SD`, `SX`, `JS`, `AH`） |
| `trade_date` | `TEXT` | 交易日期（`YYYY-MM-DD`） |
| `point_id` | `INTEGER` | 时段序号（`1`–`96`，若为小时级数据则按规则映射或置空） |
| `timestamp` | `TEXT` | 精确时间戳（`YYYY-MM-DD HH:MM:SS`） |
| `da_price` | `REAL` | 日前出清电价（元/MWh），对应业务口径 `rq_price` |
| `rt_price` | `REAL` | 实时出清电价（元/MWh），对应业务口径 `ss_price` |
| `price_gap` | `REAL` | 实时与日前价差（`rt_price - da_price`） |
| `total_load` | `REAL` | 系统总负荷（MW，可为空） |
| `net_load` | `REAL` | 净负荷（MW，可为空） |
| `is_negative` | `INTEGER` | 负电价标记（`1` 为负电价，`0` 为非负） |
| `source_id` | `TEXT` | 数据来源标识（用于溯源） |

> **联合主键**：`(province, timestamp, source_id)`

### 3.2 分时电价与代理购电表 (`market_tou_tariffs`)
| 字段名 | 类型 | 约束 / 说明 |
| :--- | :--- | :--- |
| `province` | `TEXT` | 省份编码 |
| `effective_month` | `TEXT` | 生效月份（`YYYY-MM`） |
| `voltage_level` | `TEXT` | 电压等级（如 `1-10kV`, `35kV`, `110kV`） |
| `user_type` | `TEXT` | 用电类别（如 `两部制大工业`, `单一制一般工商业`） |
| `period_type` | `TEXT` | 时段类型（`尖峰`, `高峰`, `平段`, `低谷`, `深谷`） |
| `price_kwh` | `REAL` | 综合到户电价（元/kWh） |
| `source_id` | `TEXT` | 数据来源（如 `zhidian_dc`） |

### 3.3 气象边界特征表 (`weather_boundary_features`)
| 字段名 | 类型 | 约束 / 说明 |
| :--- | :--- | :--- |
| `province` | `TEXT` | 省份编码 |
| `station_tag` | `TEXT` | 观测点标签（如 `GD_LOAD_CENTER`, `SD_PV_BASE`） |
| `timestamp` | `TEXT` | 时间戳（`YYYY-MM-DD HH:MM:SS`） |
| `temperature` | `REAL` | 气温（$^\circ\text{C}$） |
| `humidity` | `REAL` | 相对湿度（`%`） |
| `precipitation` | `REAL` | 降雨量（mm） |
| `wind_speed_100m` | `REAL` | 100 米高空风速（m/s） |
| `shortwave_rad` | `REAL` | 短波辐射（$\text{W/m}^2$） |
| `source_id` | `TEXT` | 数据源（如 `open_meteo`, `ecmwf`） |

### 3.4 采集任务与质量审计账本 (`task_ledger`)
参考 `china-power-market-agent` 的治理规范，记录每次数据拉取的状态与自检结果：
| 字段名 | 类型 | 说明 |
| :--- | :--- | :--- |
| `task_id` | `TEXT` | 任务唯一 UUID |
| `adapter_name` | `TEXT` | 执行的适配器名称 |
| `target_date` | `TEXT` | 目标业务日期 |
| `status` | `TEXT` | `SUCCESS` / `PARTIAL` / `FAILED` |
| `record_count` | `INTEGER` | 写入记录数（如 96 点完整性校验） |
| `audit_notes` | `TEXT` | 异常说明（缺失点位、价格越界、来源校验失败等） |
| `created_at` | `TEXT` | 执行完成时间戳 |

---

## 4. 数据源适配器接口规范（Adapter Contract）

`power-kit` 中所有数据源均需继承统一的抽象基类 `BasePowerDataAdapter`，实现以下四个标准方法：

```python
from abc import ABC, abstractmethod
import pandas as pd

class BasePowerDataAdapter(ABC):
    source_id: str

    @abstractmethod
    def fetch(self, province: str, start_date: str, end_date: str, **kwargs) -> any:
        """从远端 API、网页或本地文件读取原始数据"""
        pass

    @abstractmethod
    def normalize(self, raw_data: any) -> pd.DataFrame:
        """清洗字段名、统一单位（元/MWh）、对齐 15 分钟/小时级时间轴"""
        pass

    @abstractmethod
    def validate(self, df: pd.DataFrame) -> tuple[bool, list[str]]:
        """
        数据质量自检清单：
        1. 时间戳连续性与 96 点完整性检查
        2. 价格合理性边界检查（结合各省申报/出清上下限）
        3. 空值与重复主键检查
        """
        pass

    def run_pipeline(self, province: str, start_date: str, end_date: str) -> dict:
        """标准执行入口：fetch -> normalize -> validate -> 入库并写 task_ledger"""
        pass
```

---

## 5. 分阶段开发路线图（MVP Roadmap）

1. **Phase 1：静态基座与免费气象打通**
   * 实现 `LocalCSVAdapter`（接入 GitHub 96 点样本与智电 DC 导出的分时电价 CSV）。
   * 实现 `OpenMeteoAdapter`，完成广东/山东气象特征与电价时间轴的对齐与重采样（小时级插值对齐至 15 分钟）。
   * 初始化 `SQLite` 数据库与 `task_ledger` 审计表。
2. **Phase 2：公开行情自动化与质量监控**
   * 扩展官方公众区/第三方行情聚合解析适配器，支持每日定时拉取并触发自检告警。
   * 补齐交易日历（工作日/周末/节假日）与煤价宏观边界表。
3. **Phase 3：策略引擎与 AI Agent 对接**
   * 基于统一 Schema 输出标准特征宽表，对接 `Pyomo + HiGHS` 储能套利回测模块与 `epftoolbox` 预测基线。
   * 预留商业 API（澄脉/LXE-Data）适配器接口，支持平滑切换至生产级实时数据。

---

## 6. v1.1 扩展：电力市场资讯与政策公告采集（`PowerNewsCrawlerAdapter`）

> 以下为在 v1.0 原文基础上新增的本地实现扩展说明（数据源库 `market_data.sqlite3` 升至 `user_version = 2`，旧 v1 库首次打开时先生成 `.bak-v1-<UTC时间戳>` 备份再事务升级）。

### 6.1 资讯与政策公告表 (`market_news`)
| 字段名 | 类型 | 约束 / 说明 |
| :--- | :--- | :--- |
| `news_id` | `TEXT` | 基于 `source_id\|url` 的 16 位 SHA-256 稳定标识 |
| `province` | `TEXT` | 31 省标准编码或 `NATIONAL`（跨省/全国） |
| `publish_date` | `TEXT` | 发布日期（`YYYY-MM-DD`） |
| `published_at` | `TEXT` | 精确发布时间（`YYYY-MM-DD HH:MM:SS`） |
| `category` | `TEXT` | `spot` / `policy` / `notice` / `industry` |
| `title` | `TEXT` | 标题 |
| `url` | `TEXT` | 原文链接（仅接受 `http://` 或 `https://`） |
| `source_id` | `TEXT` | 信息源标识 |
| `doc_number` | `TEXT` | 可选发文字号（归一化为 `机构〔YYYY〕N号`） |
| `summary` | `TEXT` | 可选摘要（最长 240 字符） |
| `content` | `TEXT` | 可选正文（最长 200,000 字符） |
| `content_hash` | `TEXT` | 内容变更 SHA-256 摘要 |
| `fetched_at` | `TEXT` | 采集完成 UTC 时间戳 |

> **联合主键**：`(source_id, url)`

### 6.2 适配器与合规边界
* 实现类：`powerkit.datasource.adapters.news_crawler.PowerNewsCrawlerAdapter`（支持公开静态 HTML、RSS 2.0/Atom XML、JSON 列表及本地离线文件）。
* 内置预设（`NEWS_SOURCE_PRESETS`）：`bjx_spot`、`bjx_policy`、`bjx_news`、`cpnn_industry`、`chinapower_policy`、`chinapower_news`。
* 反爬合规：遇 HTTP `401/403/412/429` 或 WAF/验证码挑战立即停止或跳过并记录 `task_ledger.audit_notes`，禁止绕过、求解或伪造重试。
* 公告桥接：`sync_news_to_notices`（CLI `--sync-notices`）通过临时 JSON 复用 `powerkit.notices.import_notice` 将 `notice`/`policy` 类记录同步至教学库 `notices` 表（不修改 `power.sqlite3` Schema）。
* CLI 入口：`powerkit ds-crawl-news` 与 `powerkit ds-news`。

### 6.3 正文、去重和定时任务

- 静态正文优先提取正文容器，处理嵌套区块、换行、短章节标题及署名，过滤页脚与重复相邻段落。列表刷新或详情失败不会用空正文覆盖原有完整快照。历史正文需在再次抓取详情后才会更新。
- 保留各源独立记录。CLI、Web 和导出先按条件筛选，再按去除片段与 `utm_*` 参数的链接合并并优先选取正文较完整的记录，最后应用条数限制。不同链接仅在同日、标题与正文去空白后一致且正文至少 80 字符时合并。同步教学公告时对当批候选应用相同的去重键。任务账本统计各来源原始写入量。
- `scripts/install-news-timer.sh` 安装用户级 `powerkit-news.timer`，每天 08:00（Asia/Shanghai）调度 `powerkit.datasource.daily_news`。仅采集各源当前列表页，支持正文的各源取前 5 条，详情请求间隔 1 秒。定时任务不会补抓离线期间所有历史页面。
