"""
Called by the Next.js API to generate a self-contained dashboard HTML for a date range.
Usage: python generate_range.py <start> <end> <out_slug> [insights]
Pass "insights" as the 4th arg to generate the 14 per-Q LLM analyst paragraphs
(slower, ~30-90s extra). Omit it for raw-data-only generation (fast, no LLM calls).
Writes nextjs/public/<out_slug>.html
"""
import sys
import os
import json
import tempfile
from contextlib import closing
import pandas as pd
import psycopg2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from backend import compute as compute_mod


def _sync_assets():
    """Refresh nextjs/public/dashboard/ from dashboard/ before building.

    The generated report loads its JSX from /dashboard/*.jsx, which is served
    from nextjs/public/dashboard/ (and, on EC2, from the copy CI rsyncs to
    ~/app/public/). dashboard/ is the source of truth — see
    scripts/sync_dashboard_assets.py. Best-effort: a report must still be
    produced if the helper is missing or the checkout is read-only.
    """
    script = os.path.join(ROOT, "scripts", "sync_dashboard_assets.py")
    if not os.path.isfile(script):
        return
    try:
        import subprocess
        subprocess.run([sys.executable, script], cwd=ROOT, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:  # noqa: BLE001 — never fail a report over asset sync
        print(f"  [sync] dashboard asset sync skipped: {e}", file=sys.stderr)


def main():
    if len(sys.argv) < 4:
        print("Usage: generate_range.py <start> <end> <slug> [insights]", file=sys.stderr)
        sys.exit(1)

    start, end, slug = sys.argv[1], sys.argv[2], sys.argv[3]
    with_insights = len(sys.argv) > 4 and sys.argv[4] == "insights"
    try:
        path, info = generate_report(start, end, slug, with_insights=with_insights)
    except ValueError as error:
        print(error, file=sys.stderr)
        sys.exit(2)
    print(f"OK:{path}:{info['totalPosts']}:{info['relevantPosts']}")


def generate_report(start, end, slug, *, with_insights=False, out_dir=None, require_insights=False, macro_evidence=None):
    with closing(psycopg2.connect(dbname="chicom_dashboard", user="postgres", host="localhost")) as conn:
        # A server-side cursor transfers batches without retaining the full
        # result in libpq while pandas builds the report frame.
        with conn.cursor(name="custom_report_posts") as cur:
            cur.execute("""
                SELECT id::text AS id, group_id, created_date, content, master_topic,
                       sub_topic, persona, sentiment, is_relevant AS relevant, batch_label,
                       post_type, post_id
                FROM pooled_posts_all
                WHERE created_date >= %s::date
                  AND created_date < (%s::date + 1)
            """, (start, end))
            rows = list(cur)
            cols = [column[0] for column in cur.description]

    df = pd.DataFrame(rows, columns=cols)
    del rows

    if df.empty:
        raise ValueError(f"No data for {start} to {end}")

    df["created_date"] = pd.to_datetime(df["created_date"])
    # compute.py's SOA_IDS/EC_IDS are plain ints — group_id must match that type,
    # not the string the Postgres VARCHAR column round-trips as.
    df["group_id"] = pd.to_numeric(df["group_id"], errors="coerce").astype("Int64")

    _sync_assets()

    js_str, info = compute_mod.compute_all(df, skip_llm=not with_insights, report_slug=slug)

    # The visible "Insights & Recommendations" panel reads window.ExpertInsights,
    # not window.ChiComData.INSIGHTS (that one only feeds the disabled per-chart
    # AI Insight box — see shell.jsx's SHOW_INSIGHT flag). Reuse the same LLM
    # output for both so the panel actually shows something when insights run.
    insights = info.get('insights') or {}
    if require_insights:
        from insights import Q_SPECS

        missing = [question for question, *_ in Q_SPECS if not (insights.get(question) or {}).get('findings')]
        if missing:
            raise ValueError(f"Missing insights for {', '.join(missing)}")
    expert_json = json.dumps({k: v for k, v in insights.items() if v}, ensure_ascii=False)

    # Load the HTML template. On EC2 CI rsyncs nextjs/public/ → ~/app/public/,
    # the directory nginx serves, so that copy wins; locally it does not exist
    # and the repo's own nextjs/public/dashboard/ is used instead.
    template_path = next(
        (p for p in (
            os.path.join(ROOT, "public", "dashboard", "index.html"),
            os.path.join(ROOT, "nextjs", "public", "dashboard", "index.html"),
        ) if os.path.isfile(p)),
        os.path.join(ROOT, "public", "dashboard", "index.html"),
    )
    with open(template_path, encoding="utf-8") as f:
        template = f.read()

    # Inject data + expert insights into the template
    injected = (
        f"<script>\n{js_str}\n"
        f"window.D = window.ChiComData;\n"
        f"window.D2 = window.ChiComData2;\n"
        f"window.ExpertInsights = {expert_json};\n"
        + (macro_assignment(macro_evidence) + "\n" if macro_evidence else "")
        + "</script>"
    )
    html = template.replace(
        "<script>\n  // Expose globals so JSX files can access D and D2 without relying on\n"
        "  // Babel's const-to-var transpilation to leak across script boundaries.\n"
        "  window.D = window.ChiComData;\n"
        "  window.D2 = window.ChiComData2;\n"
        "</script>",
        injected
    )

    # Write to nextjs/public/ — that's the directory Next.js actually serves
    # static files from at runtime (pm2 runs `npm start` with cwd app/nextjs)
    out_dir = out_dir or os.path.join(ROOT, "nextjs", "public")
    html_path = os.path.join(out_dir, f"{slug}.html")
    write_report_html(html_path, html)
    return html_path, info


def macro_assignment(evidence):
    explainability = {
        question: {"evidence": entry["macroRealityEvidence"], "insight": entry["relevantFactsForBoost"]}
        for question, entry in evidence.items()
    }
    data = json.dumps(explainability, ensure_ascii=True).replace("<", "\\u003c")
    return f"window.Explainability = {data};"


def write_report_html(html_path, html):
    directory = os.path.dirname(html_path)
    os.makedirs(directory, exist_ok=True)
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=directory, suffix=".tmp", delete=False
        ) as output:
            temp_path = output.name
            output.write(html)
        os.replace(temp_path, html_path)
        temp_path = None
    finally:
        if temp_path is not None:
            os.unlink(temp_path)


if __name__ == "__main__":
    main()
