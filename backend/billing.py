"""Store provider-reported token usage and the estimated cost at request time."""

import os
from contextlib import closing
from decimal import Decimal
from pathlib import Path


# Standard Anthropic USD per million tokens. Reports use a five-minute prompt cache.
# https://platform.claude.com/docs/en/models/haiku-4-5/overview
HAIKU_RATES = tuple(map(Decimal, ("1", "5", "1.25", "0.10")))
ANTHROPIC_RATES = {
    "claude-haiku-4-5": HAIKU_RATES,
    "claude-haiku-4-5-20251001": HAIKU_RATES,
}


def _connect():
    import psycopg2

    return psycopg2.connect(
        dbname=os.getenv("DB_NAME", "chicom_dashboard"),
        user=os.getenv("DB_USER", "postgres"),
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
        password=os.getenv("DB_PASSWORD"),
        connect_timeout=3,
        options="-c statement_timeout=3000",
    )


def create_usage_table():
    schema = Path(__file__).with_name("report_api_usage.sql").read_text(encoding="utf-8")
    with closing(_connect()) as conn, conn, conn.cursor() as cursor:
        cursor.execute(schema)


def record_report_usage(report_slug, question, response):
    usage = response.usage
    tokens = (
        usage.input_tokens,
        usage.output_tokens,
        getattr(usage, "cache_creation_input_tokens", None) or 0,
        getattr(usage, "cache_read_input_tokens", None) or 0,
    )
    rates = ANTHROPIC_RATES.get(response.model)
    cost = sum(count * rate for count, rate in zip(tokens, rates)) / Decimal(1_000_000) if rates else None
    with closing(_connect()) as conn, conn, conn.cursor() as cursor:
        cursor.execute(
            """
            INSERT INTO report_api_usage (
                provider, provider_message_id, report_slug, question, model,
                input_tokens, output_tokens, cache_write_tokens, cache_read_tokens,
                estimated_cost_usd
            ) VALUES ('anthropic', %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (provider, provider_message_id) DO NOTHING
            """,
            (response.id, report_slug, question, response.model, *tokens, cost),
        )


if __name__ == "__main__":
    create_usage_table()
