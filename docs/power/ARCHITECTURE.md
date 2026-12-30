# PowerDesk 模块边界

仓库使用一个 Python 发行包和四个业务子包，共享命令行、Web 入口与本地配置。原有 Python 模块和 SQLite 数据目录继续使用。启动、文件字段和验证示例见[现货研究与对账](BUSINESS.md)。

| 子包 | 职责 | 主要实现与数据 |
| --- | --- | --- |
| `powerkit.intel` | 政策检索、规则资料和市场资讯 | 复用 `policy`、`datasource.news_identity`、新闻采集器、`daily_news` 等模块。资讯保存在行情库 |
| `powerkit.quant` | 电价时间轴、滚动预测、储能调度与收益 | `grid`、`price_forecast`、`storage_economics`。复用 `datasource.features` 与 `engine.storage_dispatch`，可直接分析文件或查询行情库 |
| `powerkit.settle` | 表格清洗、账单核对、零售组合和自定义费用 | `statement`、`reconcile`、`portfolio`、`rule_pack`。复用 `cleaner`、`ingest`，可读取复盘快照 |
| `powerkit.sim` | 双区域出清和多节点教学仿真 | `sim.router`、`sim_service`、`sim_scenarios`、`engine.simulation`、`engine.clearing`。仿真会话沿用复盘库的 `sim_sessions` |

## 请求如何到达计算模块

1. 命令行在 `powerkit.cli.build_parser` 注册 `quant.cli` 和 `settle.cli`。命令入口 `powerkit`、`python -m powerkit` 与 `python -m powerkit.cli` 使用同一个解析器。
2. 工作台的 `web_ui/business.js` 管理四个表单，`business-results.js` 展示同一份结果。切换业务时保留本次页面内的输入与结果，修改输入后丢弃过期结果。文件解析接口仅接收文件名和内容。
3. `powerkit.web.create_app` 负责应用组装、同源检查、请求限制和错误响应。仿真、研究和结算分别在各自 `router.py` 声明路由。计算和导出交给线程池。
4. CLI 和 Web 都通过 `quant.service` 或 `settle.service` 选择数据来源，再调用业务函数。同一套校验、计算和报告代码服务不同入口。
5. `powerkit.inputs` 负责有限十进制数与 JSON 校验，`ingest.tabular` 读取有表头的文件，`report_tables` 提供流式工作簿和文本转义。`reports.write_business_report` 检查输入与目标路径，复用原子写入逻辑。

## 计算与存储边界

- 四个子包互不直接导入。业务模块可调用通用计算原语。行情研究通过共享的储能引擎算策略，不加载仿真会话。按户应收对账通过 `portfolio_to_items` 转成统一科目，复盘快照通过 `run_snapshot_to_items` 转换。
- 导入命令行解析器或创建 Web 应用不需要预加载 pandas、NumPy、openpyxl、新闻抓取器，也不会初始化业务数据库。子包公开符号可通过 `__all__` 和 `dir()` 查询。首次访问按需导出的符号时解析并缓存。
- 默认数据目录为 `$POWER_HOME`，未设置时使用 `~/.powerkit`。购电复盘与仿真读取 `power.sqlite3`，行情与资讯使用 `market_data.sqlite3`。跨库公告同步仅在显式调用 `sync_news_to_notices` 时加载教学库写入逻辑。
- 直接使用研究和对账文件不新增数据库表，也不自动保存工作簿或上传文件。库内行情的结果包含本轮查询数据版本，网页导出时重查并核对版本。版本号用于识别输入变化，不用来证明来源真实性。
- 储能调度在离散能量网格上进行。每个时段分别维护可达充电、放电前态的单调队列，状态转移的时间复杂度为 O(时段数 × 状态数)。回溯仅保存前态编号。预测模型的训练窗口、缺失填补和区间校准均限定在预测日之前。
- 自定义结算包的状态固定为 `custom_unverified`。教学模型、程序核对结果、检索到的政策文件都不会改变官方规则核验状态。

## 验证入口

| 测试文件 | 检查内容 |
| --- | --- |
| [模块边界](../../tests/test_power_architecture_boundaries.py) | 绝对和相对导入、延迟加载、子进程冷启动、公开符号 |
| [储能调度](../../tests/test_power_quant_dispatch.py) | 枚举最优解对照、能量闭合、需量变化、负价、亏损日与回撤 |
| [逐日预测](../../tests/test_power_quant_forecast.py) | 修改未来数据不影响历史预测、训练窗口、滞后尺度、样本外回放 |
| [账单与组合核对](../../tests/test_power_settle_audit.py) | 金额精度、量价验算、误差归因、偏差考核、严格字段、报告回读 |
| [业务全流程](../../tests/test_power_business_workflows.py) | 合成样本、表格解析、CLI 与 HTTP 一致性、分户容差、行情版本和文件保护 |
| [行情适配器](../../tests/test_power_datasource_adapters.py) | 多来源粒度、终点标签、时间与编号冲突、数据质量分级 |
| [可选浏览器测试](../../tests/browser_business.py) | 上传、键盘和筛选、亏损日跳转、客户分时费用、应收交接、移动端布局和 Excel 下载回读 |

运行 `python -m unittest discover -s tests -v` 覆盖全部业务和原有教学流程。安装包中同时包含页面资源和合成样例，构建后建议从仓库外运行同一组样本检查。

浏览器测试单独运行，普通安装和默认测试无需 Playwright。它在临时目录里用 FastAPI 的 TestClient 处理所有网页请求，不监听端口，不访问外站。测试优先使用系统路径中的 `google-chrome` 或 `chromium`，两者均无时需先运行 `python -m playwright install chromium` 安装浏览器。

```bash
python -m pip install playwright
python -m unittest discover -s tests -p browser_business.py -v
```
