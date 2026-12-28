CREATE TABLE IF NOT EXISTS datasets (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    meta_json TEXT NOT NULL,
    source_digest TEXT NOT NULL,
    parser_version TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('valid', 'invalid')),
    created_at TEXT NOT NULL,
    row_count INTEGER NOT NULL CHECK (row_count >= 0)
);

CREATE TABLE IF NOT EXISTS observations (
    dataset_id TEXT NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    source_row INTEGER NOT NULL,
    series_id TEXT,
    slot INTEGER,
    raw_json TEXT NOT NULL,
    normalized_json TEXT,
    PRIMARY KEY (dataset_id, source_row)
);

CREATE INDEX IF NOT EXISTS idx_observations_series_slot
    ON observations(dataset_id, series_id, slot);

CREATE TABLE IF NOT EXISTS issues (
    dataset_id TEXT NOT NULL REFERENCES datasets(id) ON DELETE CASCADE,
    seq INTEGER NOT NULL,
    code TEXT NOT NULL,
    severity TEXT NOT NULL CHECK (severity IN ('error', 'warning', 'info')),
    series_id TEXT,
    slot INTEGER,
    source_rows_json TEXT NOT NULL,
    field TEXT,
    message TEXT NOT NULL,
    hint TEXT,
    PRIMARY KEY (dataset_id, seq)
);

CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    fingerprint TEXT NOT NULL UNIQUE,
    dataset_id TEXT NOT NULL REFERENCES datasets(id) ON DELETE RESTRICT,
    operation TEXT NOT NULL,
    model_id TEXT NOT NULL,
    engine_version TEXT NOT NULL,
    params_json TEXT NOT NULL,
    result_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_runs_dataset
    ON runs(dataset_id, created_at);

CREATE TABLE IF NOT EXISTS notices (
    id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    market TEXT NOT NULL,
    doc_number TEXT NOT NULL,
    content_digest TEXT NOT NULL,
    title TEXT NOT NULL,
    published_at TEXT NOT NULL,
    effective_from TEXT,
    source_url TEXT,
    summary TEXT,
    supersedes_id TEXT REFERENCES notices(id),
    created_at TEXT NOT NULL,
    UNIQUE (source, doc_number, content_digest)
);
CREATE TABLE IF NOT EXISTS alerts (
    id TEXT PRIMARY KEY,
    rule_id TEXT NOT NULL,
    dedup_key TEXT NOT NULL UNIQUE,
    market TEXT NOT NULL,
    portfolio_id TEXT,
    delivery_date TEXT,
    run_id TEXT REFERENCES runs(id),
    severity TEXT NOT NULL CHECK (severity IN ('info', 'warning', 'error')),
    metric_value TEXT,
    threshold_value TEXT,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sim_sessions (
    id TEXT PRIMARY KEY,
    scenario_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('power', 'seller')),
    attempt_no INTEGER NOT NULL CHECK (attempt_no >= 1),
    status TEXT NOT NULL CHECK (status IN ('in_progress', 'completed')),
    state_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (scenario_id, attempt_no)
);
CREATE INDEX IF NOT EXISTS idx_sim_sessions_scenario
    ON sim_sessions(scenario_id, attempt_no);
CREATE INDEX IF NOT EXISTS idx_sim_sessions_created
    ON sim_sessions(created_at);
