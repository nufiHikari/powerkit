-- power-kit 数据源统一时序与任务审计表结构（独立库 market_data.sqlite3）
-- 时间轴统一采用东八区（Asia/Shanghai），以 15 分钟（每日 96 点，point_id 1..96）为最高精度标准。

-- 3.1 现货电价与负荷主表
CREATE TABLE IF NOT EXISTS market_spot_prices (
    province TEXT NOT NULL,
    trade_date TEXT NOT NULL,
    point_id INTEGER,
    timestamp TEXT NOT NULL,
    da_price REAL,
    rt_price REAL,
    price_gap REAL,
    total_load REAL,
    net_load REAL,
    is_negative INTEGER NOT NULL DEFAULT 0 CHECK (is_negative IN (0, 1)),
    source_id TEXT NOT NULL,
    PRIMARY KEY (province, timestamp, source_id)
);

CREATE INDEX IF NOT EXISTS idx_spot_province_date
    ON market_spot_prices(province, trade_date);

-- 3.2 分时电价与代理购电表
CREATE TABLE IF NOT EXISTS market_tou_tariffs (
    province TEXT NOT NULL,
    effective_month TEXT NOT NULL,
    voltage_level TEXT NOT NULL,
    user_type TEXT NOT NULL,
    period_type TEXT NOT NULL,
    price_kwh REAL NOT NULL,
    source_id TEXT NOT NULL,
    PRIMARY KEY (province, effective_month, voltage_level, user_type, period_type, source_id)
);

-- 3.3 气象边界特征表
CREATE TABLE IF NOT EXISTS weather_boundary_features (
    province TEXT NOT NULL,
    station_tag TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    temperature REAL,
    humidity REAL,
    precipitation REAL,
    wind_speed_100m REAL,
    shortwave_rad REAL,
    source_id TEXT NOT NULL,
    PRIMARY KEY (province, station_tag, timestamp, source_id)
);

CREATE INDEX IF NOT EXISTS idx_weather_province_ts
    ON weather_boundary_features(province, timestamp);

-- 3.4 采集任务与质量审计账本
CREATE TABLE IF NOT EXISTS task_ledger (
    task_id TEXT PRIMARY KEY,
    adapter_name TEXT NOT NULL,
    target_date TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('SUCCESS', 'PARTIAL', 'FAILED')),
    record_count INTEGER NOT NULL CHECK (record_count >= 0),
    audit_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_ledger_adapter_date
    ON task_ledger(adapter_name, target_date, created_at);

-- Phase 2 扩展：中国电力市场交易日历表
CREATE TABLE IF NOT EXISTS market_calendar (
    trade_date TEXT PRIMARY KEY,
    day_type TEXT NOT NULL CHECK (day_type IN ('workday', 'weekend', 'holiday')),
    is_workday INTEGER NOT NULL CHECK (is_workday IN (0, 1)),
    is_holiday INTEGER NOT NULL CHECK (is_holiday IN (0, 1)),
    holiday_name TEXT,
    industrial_load_factor REAL NOT NULL DEFAULT 1.0,
    source_id TEXT NOT NULL
);

-- Phase 2 扩展：燃料与宏观价格基准表（如秦皇岛动力煤指数）
CREATE TABLE IF NOT EXISTS macro_fuel_benchmarks (
    trade_date TEXT NOT NULL,
    index_code TEXT NOT NULL,
    index_name TEXT NOT NULL,
    price_cny_per_ton REAL NOT NULL,
    heat_kcal INTEGER,
    source_id TEXT NOT NULL,
    PRIMARY KEY (trade_date, index_code, source_id)
);

-- 3.5 电力市场资讯与政策公告表
CREATE TABLE IF NOT EXISTS market_news (
    news_id TEXT NOT NULL,
    province TEXT NOT NULL,
    publish_date TEXT NOT NULL,
    published_at TEXT NOT NULL,
    category TEXT NOT NULL CHECK (category IN ('spot', 'policy', 'notice', 'industry')),
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    source_id TEXT NOT NULL,
    doc_number TEXT,
    summary TEXT,
    content TEXT,
    content_hash TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (source_id, url)
);

CREATE INDEX IF NOT EXISTS idx_news_province_date
    ON market_news(province, publish_date DESC);

CREATE INDEX IF NOT EXISTS idx_news_category_date
    ON market_news(category, publish_date DESC);
