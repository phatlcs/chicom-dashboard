CREATE TABLE IF NOT EXISTS report_api_usage (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    provider TEXT NOT NULL,
    provider_message_id TEXT NOT NULL,
    report_slug TEXT NOT NULL,
    question TEXT NOT NULL,
    model TEXT NOT NULL,
    input_tokens INTEGER NOT NULL CHECK (input_tokens >= 0),
    output_tokens INTEGER NOT NULL CHECK (output_tokens >= 0),
    cache_write_tokens INTEGER NOT NULL CHECK (cache_write_tokens >= 0),
    cache_read_tokens INTEGER NOT NULL CHECK (cache_read_tokens >= 0),
    estimated_cost_usd NUMERIC(18, 8) CHECK (estimated_cost_usd >= 0),
    UNIQUE (provider, provider_message_id)
);

CREATE INDEX IF NOT EXISTS report_api_usage_recent
    ON report_api_usage (recorded_at DESC, id DESC);
