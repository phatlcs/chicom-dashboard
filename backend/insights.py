"""
LLM-powered insight generator for the Boost dashboard.

For each of the 14 research questions, assemble:
  - the aggregated numbers already computed by compute.py
  - a small sample of representative raw Vietnamese posts from the CSV

and ask Claude Haiku 4.5 to write a 3-5 sentence Vietnamese analyst-style
summary. Cached on disk by content-hash so rebuilds with unchanged data
pay zero LLM cost.

Becomes a no-op (returns {Q1: None, ...}) when ANTHROPIC_API_KEY is
unset or skip_llm=True — the dashboard JSX falls back to its existing
terse template in that case.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import pandas as pd


# ── Config ──────────────────────────────────────────────────────────────────

_BACKEND_DIR = Path(__file__).resolve().parent
_PROJECT_DIR = _BACKEND_DIR.parent

MODEL_ID        = "claude-haiku-4-5-20251001"
MAX_TOKENS      = 1200
TEMPERATURE     = 0.3
SAMPLES_PER_Q   = 8
SAMPLE_CHARS    = 300
CACHE_PATH      = Path(os.getenv("INSIGHT_CACHE_PATH",
                                 _PROJECT_DIR / ".insight_cache.json"))
# Hand-written insights used as a fallback when no API key is available.
# Loaded into INSIGHTS for any Q that has a non-empty string here.
MANUAL_PATH     = _BACKEND_DIR / "insights_manual.json"
# Official Amazon VN knowledge-base feed. The `Month` column (1-12) selects
# which articles apply to the report being generated (July report → month 7).
KB_PATH         = _PROJECT_DIR / "AGS_Knowledge_Base.csv"

# Master-topic ID → full English name mapping (used to scrub codes from LLM input)
_MT_NAME_MAP = {
    'mt1': 'Others', 'mt2': 'Selling on Amazon (SOA)', 'mt3': 'Logistics & fulfillment',
    'mt4': 'Account health', 'mt5': 'Third-party services', 'mt6': 'Account creation',
    'mt7': 'Advertising', 'mt8': 'Listing & catalog', 'mt9': 'Brand Registry & IP',
}


def _load_manual() -> dict:
    if not MANUAL_PATH.is_file():
        return {}
    try:
        data = json.loads(MANUAL_PATH.read_text(encoding="utf-8"))
        # Drop comment keys, keep only Q-prefixed entries with non-empty strings
        return {
            k: v.strip() for k, v in data.items()
            if k.startswith("Q") and isinstance(v, str) and v.strip()
        }
    except Exception as e:
        print(f"  [insight] failed to read {MANUAL_PATH.name}: {e}", file=sys.stderr)
        return {}


_KB_COLUMNS = (
    "Link ID", "Title", "Description", "content_summary",
    "Short_url (Nexi dùng dẫn link)", "category",
)


def _load_kb_rows(months: set[int]) -> list[dict]:
    """Return knowledge-base articles whose `Month` matches the report months.

    Reads AGS_Knowledge_Base.csv (project root, next to .env). Rows without a
    month are skipped so only articles published for this report's month are
    included in the LLM context. Returns [] if the file is missing.
    """
    if not KB_PATH.is_file():
        print(f"  [insight] {KB_PATH.name} not found — running without KB context",
              file=sys.stderr)
        return []
    try:
        df = pd.read_csv(KB_PATH, dtype=str, keep_default_na=False)
    except Exception as e:
        print(f"  [insight] failed to read {KB_PATH.name}: {e}", file=sys.stderr)
        return []
    # CSV headers carry trailing spaces (e.g. "Short_url (Nexi dùng dẫn link) ")
    df.columns = [str(c).strip() for c in df.columns]
    if "Month" not in df.columns:
        print(f"  [insight] {KB_PATH.name} has no 'Month' column — skipping KB", file=sys.stderr)
        return []

    def _month_key(v: str) -> int | None:
        v = str(v).strip()
        if not v.isdigit() or not (1 <= int(v) <= 12):
            return None
        return int(v)

    mask = df["Month"].map(_month_key).isin(months)
    rows = df[mask]
    cols = [c for c in _KB_COLUMNS if c in rows.columns]
    return rows[cols].to_dict(orient="records")


def _period_label(dts: pd.Series) -> str:
    """Human label for the report period, e.g. 'July 2026' or 'May 2026 – Jun 2026'."""
    if dts is None or len(dts) == 0:
        return ""
    lo, hi = dts.min(), dts.max()
    lo_s, hi_s = lo.strftime("%B %Y"), hi.strftime("%B %Y")
    return lo_s if lo_s == hi_s else f"{lo_s} – {hi_s}"


# ── Utility helpers ─────────────────────────────────────────────────────────

def _scrub_mt_codes(obj):
    """Recursively replace MT code strings (mt1..mt9) with full topic names
    so the LLM never sees or echoes internal IDs."""
    if isinstance(obj, str):
        return _MT_NAME_MAP.get(obj, obj)
    if isinstance(obj, dict):
        return {_scrub_mt_codes(k): _scrub_mt_codes(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_scrub_mt_codes(v) for v in obj]
    return obj


def _load_env() -> None:
    """Tiny .env loader so callers don't need python-dotenv as a hard dep."""
    for candidate in (_BACKEND_DIR / ".env", _PROJECT_DIR / ".env"):
        if not candidate.is_file():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            k = k.strip()
            v = v.strip().strip('"').strip("'")
            os.environ.setdefault(k, v)


def _load_cache() -> dict:
    if not CACHE_PATH.is_file():
        return {}
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _save_cache(cache: dict) -> None:
    try:
        CACHE_PATH.write_text(
            json.dumps(cache, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except Exception as e:
        print(f"  [insight] cache write failed: {e}", file=sys.stderr)


def _hash_payload(payload: Any) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      default=str).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


_URL_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)


def _clean_snippet(text: str, max_chars: int = SAMPLE_CHARS) -> str:
    if not isinstance(text, str):
        return ""
    s = _URL_RE.sub("", text)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_chars:
        s = s[: max_chars - 1].rstrip() + "…"
    return s


def _sample_from(series: pd.Series, n: int = SAMPLES_PER_Q) -> list[str]:
    """Return up to n cleaned, deduplicated content snippets."""
    if series is None or len(series) == 0:
        return []
    cleaned = (
        series.fillna("").astype(str)
        .map(_clean_snippet)
    )
    cleaned = cleaned[cleaned != ""].drop_duplicates()
    if len(cleaned) == 0:
        return []
    if len(cleaned) > n:
        cleaned = cleaned.sample(n=n, random_state=42)
    return cleaned.tolist()


def _mask_by_keywords(text_lower: pd.Series, keywords: list[str]) -> pd.Series:
    parts = []
    for k in keywords:
        esc = re.escape(k.lower())
        if len(k) <= 6 and " " not in k:
            parts.append(r"\b" + esc + r"\b")
        else:
            parts.append(esc)
    pattern = "|".join(parts) if parts else None
    if pattern is None:
        return pd.Series(False, index=text_lower.index)
    return text_lower.str.contains(pattern, regex=True, na=False)


# ── Sampling strategies per Q ──────────────────────────────────────────────

def _samples_q1(rel: pd.DataFrame, agg: dict) -> list[str]:
    q1_master = agg.get("q1_master", [])
    top_mts = [m["id"] for m in q1_master[:3]]
    if "mt_id" not in rel.columns:
        return _sample_from(rel.get("content"))
    pool = rel[rel["mt_id"].isin(top_mts)] if top_mts else rel
    return _sample_from(pool.get("content"))


def _samples_q2(rel: pd.DataFrame, agg: dict) -> list[str]:
    q2_matrix = agg.get("q2_matrix", {})
    best_mt, best_p, best_v = None, None, -1
    for mt_id, row in q2_matrix.items():
        for p_id, v in row.items():
            if v > best_v:
                best_mt, best_p, best_v = mt_id, p_id, v
    if best_mt is None:
        return _sample_from(rel.get("content"))
    pool = rel
    if "mt_id" in pool.columns:
        pool = pool[pool["mt_id"] == best_mt]
    if "persona_id" in pool.columns:
        pool = pool[pool["persona_id"] == best_p]
    return _sample_from(pool.get("content"))


def _samples_q3(rel: pd.DataFrame, agg: dict) -> list[str]:
    subs = agg.get("q3_subs", [])
    if not subs or "sub_topic" not in rel.columns:
        return _sample_from(rel.get("content"))
    seller_top   = sorted(subs, key=lambda s: -s["diff"])[:2]
    prospect_top = sorted(subs, key=lambda s:  s["diff"])[:2]
    persona = rel["persona"].fillna("")
    out: list[str] = []
    for entry in seller_top:
        pool = rel[(rel["sub_topic"] == entry["vn"]) & persona.str.contains("Seller", na=False)]
        out.extend(_sample_from(pool.get("content"), n=2))
    for entry in prospect_top:
        pool = rel[(rel["sub_topic"] == entry["vn"]) & persona.str.contains("Prospect", na=False)]
        out.extend(_sample_from(pool.get("content"), n=2))
    return out[:SAMPLES_PER_Q]


def _samples_q4(rel: pd.DataFrame, agg: dict) -> list[str]:
    q4_events = agg.get("q4_events", [])
    week_starts = agg.get("week_starts", [])
    if not q4_events or not week_starts:
        return _sample_from(rel.get("content"))
    idx = q4_events[0]["week"]
    if idx >= len(week_starts):
        return _sample_from(rel.get("content"))
    ws = week_starts[idx]
    pool = rel[rel["week_start"] == ws] if "week_start" in rel.columns else rel
    return _sample_from(pool.get("content"))


def _samples_q5_q6(rel: pd.DataFrame, agg: dict) -> list[str]:
    neg = rel[rel.get("sentiment") == "negative"] if "sentiment" in rel.columns else rel.iloc[0:0]
    peak = agg.get("peak_window", {})
    hours = peak.get("hours") or list(range(24))
    if "hour" in neg.columns:
        neg = neg[neg["hour"].isin(hours)]
    return _sample_from(neg.get("content"))


def _samples_q7(rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q7_TRIGGER_KW, Q7_BENEFIT_KW
    if "content" not in rel.columns:
        return []
    text = rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for v in list(Q7_TRIGGER_KW.values()) + list(Q7_BENEFIT_KW.values()):
        kws.extend(v)
    mask = _mask_by_keywords(text, kws)
    pos_mask = (rel.get("sentiment") == "positive") if "sentiment" in rel.columns else pd.Series(False, index=rel.index)
    pool = rel[mask & pos_mask]
    if len(pool) < SAMPLES_PER_Q:
        pool = rel[mask]
    return _sample_from(pool.get("content"))


def _samples_q8(soa_rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q8_TRIGGER_KW
    if "content" not in soa_rel.columns:
        return []
    text = soa_rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for v in Q8_TRIGGER_KW.values():
        kws.extend(v)
    mask = _mask_by_keywords(text, kws)
    neg_mask = (soa_rel.get("sentiment") == "negative") if "sentiment" in soa_rel.columns else pd.Series(False, index=soa_rel.index)
    pool = soa_rel[mask & neg_mask]
    return _sample_from(pool.get("content"))


def _samples_q9(rel: pd.DataFrame, agg: dict) -> list[str]:
    q7p = agg.get("q9_q7_personas", [])
    q8p = agg.get("q9_q8_personas", [])
    picks: list[str] = []
    for entry in ((q7p[0] if q7p else None), (q8p[0] if q8p else None)):
        if not entry:
            continue
        pool = rel[rel.get("persona") == entry["name"]] if "persona" in rel.columns else rel.iloc[0:0]
        picks.extend(_sample_from(pool.get("content"), n=4))
    return picks[:SAMPLES_PER_Q] or _sample_from(rel.get("content"))


def _samples_q10(rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q10_CATEGORY_KW
    q10_top = agg.get("q10_top", [])
    names = [c["name"] for c in q10_top[:2]]
    if "content" not in rel.columns:
        return []
    text = rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for n in names:
        kws.extend(Q10_CATEGORY_KW.get(n, []))
    mask = _mask_by_keywords(text, kws) if kws else pd.Series(False, index=text.index)
    return _sample_from(rel[mask].get("content")) or _sample_from(rel.get("content"))


def _samples_q11(soa_rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q11_TOOL_KW
    q11_tools = agg.get("q11_tools", [])
    names = [t["name"] for t in q11_tools[:2]]
    if "content" not in soa_rel.columns:
        return []
    text = soa_rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for n in names:
        kws.extend(Q11_TOOL_KW.get(n, []))
    mask = _mask_by_keywords(text, kws) if kws else pd.Series(False, index=text.index)
    pool = soa_rel[mask]
    if "sentiment" not in pool.columns or len(pool) == 0:
        return _sample_from(pool.get("content"))
    pos_s = _sample_from(pool[pool["sentiment"] == "positive"].get("content"), n=4)
    neg_s = _sample_from(pool[pool["sentiment"] == "negative"].get("content"), n=4)
    return (pos_s + neg_s)[:SAMPLES_PER_Q] or _sample_from(pool.get("content"))


def _samples_q12(soa_rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q12_SERVICE_KW, SEEK_PHRASES
    q12_services = agg.get("q12_services", [])
    names = [s["name"] for s in q12_services[:3]]
    if "content" not in soa_rel.columns:
        return []
    text = soa_rel["content"].fillna("").str.lower()
    svc_kws: list[str] = []
    for n in names:
        svc_kws.extend(Q12_SERVICE_KW.get(n, []))
    svc_mask = _mask_by_keywords(text, svc_kws) if svc_kws else pd.Series(False, index=text.index)
    seek_mask = _mask_by_keywords(text, SEEK_PHRASES)
    pool = soa_rel[svc_mask & seek_mask]
    if len(pool) == 0:
        pool = soa_rel[svc_mask]
    return _sample_from(pool.get("content"))


def _samples_q13(soa_rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q13_COURSE_KW
    if "content" not in soa_rel.columns:
        return []
    text = soa_rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for v in Q13_COURSE_KW.values():
        kws.extend(v)
    mask = _mask_by_keywords(text, kws)
    return _sample_from(soa_rel[mask].get("content"))


def _samples_q14(soa_rel: pd.DataFrame, agg: dict) -> list[str]:
    from keywords import Q14_GROWTH_KW
    if "content" not in soa_rel.columns:
        return []
    text = soa_rel["content"].fillna("").str.lower()
    kws: list[str] = []
    for v in Q14_GROWTH_KW.values():
        kws.extend(v)
    mask = _mask_by_keywords(text, kws)
    pool = soa_rel[mask]
    if "sentiment" not in pool.columns or len(pool) == 0:
        return _sample_from(pool.get("content"))
    mix: list[str] = []
    for s in ("positive", "negative", "neutral"):
        mix.extend(_sample_from(pool[pool["sentiment"] == s].get("content"), n=3))
    return mix[:SAMPLES_PER_Q] or _sample_from(pool.get("content"))


# (question_id, title_for_prompt, sampler, scope)
Q_SPECS: list[tuple[str, str, Callable, str]] = [
    ("Q1",  "Master Topics — tỉ trọng tổng thể và phân bố theo community",     _samples_q1,   "rel"),
    ("Q2",  "Ma trận Persona × Master Topics — nhóm nào thảo luận topic nào",  _samples_q2,   "rel"),
    ("Q3",  "Seller vs Prospect — khác biệt Master Topics + sub-topics",       _samples_q3,   "rel"),
    ("Q4",  "Xu hướng Master Topics theo tháng + tuần đỉnh (auto-detect)",     _samples_q4,   "rel"),
    ("Q5",  "Sub-topic tiêu cực × ngày trong tuần",                            _samples_q5_q6, "rel"),
    ("Q6",  "Khung giờ cao điểm thảo luận tiêu cực",                           _samples_q5_q6, "rel"),
    ("Q7",  "Lý do + benefit khiến seller gia nhập Amazon",                    _samples_q7,   "rel"),
    ("Q8",  "Dấu hiệu rời bỏ Amazon + persona đang rời bỏ (SOA only)",         _samples_q8,   "soa_rel"),
    ("Q9",  "Phân bố persona trong thảo luận gia nhập vs rời bỏ",              _samples_q9,   "rel"),
    ("Q10", "Top ngành hàng được thảo luận",                                   _samples_q10,  "rel"),
    ("Q11", "Mức sử dụng tool Amazon + hài lòng vs vấn đề (SOA only)",         _samples_q11,  "soa_rel"),
    ("Q12", "Dịch vụ bên thứ 3 seller đang cần (SOA only)",                    _samples_q12,  "soa_rel"),
    ("Q13", "Khóa học seller quan tâm (SOA only)",                             _samples_q13,  "soa_rel"),
    ("Q14", "Chủ đề tăng trưởng + P&L polarity (SOA only)",                    _samples_q14,  "soa_rel"),
]


# ── LLM call ────────────────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are an expert analyst for the Vietnamese e-commerce community, writing insights for an internal dashboard for the Amazon Vietnam team.

Input:
- `title`: The research question being analyzed.
- `period`: The exact date range this report covers (e.g., "July 2026"). Use it verbatim in the scope string.
- `aggregate`: Pre-computed numbers and top items from a dataset of 40,000+ Facebook community posts.
- `samples`: 4-8 real post snippets from users (often mixing Vietnamese and English).
- `knowledge_base`: Official Amazon VN help-center articles published for this report's month (fields: Link ID, Title, Description, content_summary, category). Use as supplementary background context only — do not base analysis on these.

Task:
Produce a structured analysis in JSON format. The language of the analysis MUST be English.
Follow the existing expert_insights.json schema:

{
  "scope": "Brief string describing the data scope using the actual `period` (e.g., 'Scope: SOA (5,461 mentions) · EC (34,794 mentions) · July 2026')",
  "stats": [
    { "label": "Short label", "value": "Number/Percentage", "variant": "warn|danger|soa|ec|both", "note": "Brief context like 'Others (16,497)'" }
  ],
  "findings": [
    {
      "variant": "warn|danger|soa|ec|both",
      "label": "Punchy headline with emoji",
      "html": "<p>Detailed analysis paragraph using <strong>bolding</strong> for emphasis. Refer to specific numbers from aggregate data. Explain the 'why' based on the samples.</p>"
    }
  ],
  "recommendations": [
    "Concrete, actionable advice #1",
    "Concrete, actionable advice #2"
  ]
}

Constraints:
1. Stick strictly to the numbers in `aggregate`. Do not invent data.
2. Use `samples` to provide qualitative color and identify specific pain points.
3. Output ONLY the JSON object. No preamble, no markdown blocks.
4. Ensure 'variant' choices align with the content (e.g., 'soa' for Amazon-specific findings).
5. Always provide exactly 4 stats and exactly 3 findings.
6. NEVER output internal code names — no LNK IDs (e.g., 'LNK_080'), no MT codes (e.g., 'MT3'), no persona IDs. If you reference a master topic, use its full name (e.g., 'Logistics & fulfillment' not 'MT3'). If you reference an Amazon policy or program, use its full public name. The `knowledge_base` articles are supplementary background only — base your analysis strictly on `aggregate` and `samples`.
7. In the `scope` string, use the report's actual `period` (e.g., 'July 2026'). Never invent a quarter or copy an example date.
"""


def _record_report_usage(report_slug: str, question: str, response) -> None:
    if not report_slug or getattr(response, "usage", None) is None:
        return
    try:
        from backend.billing import record_report_usage

        record_report_usage(report_slug, question, response)
    except Exception as error:
        print(f"  [insight] could not log API usage: {error}", file=sys.stderr)


def _call_claude(title: str, payload: dict, api_key: str, report_slug: str = "", question: str = "") -> dict | None:
    """Make one LLM call. Returns dict or None on failure."""
    try:
        from anthropic import Anthropic
    except ImportError:
        print("  [insight] anthropic package not installed — pip install anthropic",
              file=sys.stderr)
        return None

    client = Anthropic(api_key=api_key)
    user_text = (
        f"title: {title}\n\n"
        f"period: {payload.get('period') or 'unknown'}\n\n"
        f"aggregate:\n{json.dumps(payload['aggregate'], ensure_ascii=False, indent=2)}\n\n"
        f"samples:\n"
        + "\n".join(f"- {s}" for s in payload.get("samples", []))
    )
    kb = payload.get("knowledge_base") or []
    if kb:
        user_text += (
            "\n\nknowledge_base (official Amazon VN articles for this report's month):\n"
            + json.dumps(kb, ensure_ascii=False, indent=2)
        )

    # Retry up to 3 times — LLM JSON output can be truncated (max_tokens) or
    # wrapped in stray markdown; a fresh call usually returns a valid object.
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            resp = client.messages.create(
                model=MODEL_ID,
                max_tokens=MAX_TOKENS + 600 + 600 * attempt,  # give retries headroom
                temperature=TEMPERATURE,
                system=[
                    {
                        "type": "text",
                        "text": _SYSTEM_PROMPT,
                        "cache_control": {"type": "ephemeral"},
                    }
                ],
                messages=[
                    {"role": "user", "content": user_text},
                ],
            )
            _record_report_usage(report_slug, question, resp)
            text = "".join(
                b.text for b in resp.content if getattr(b, "type", None) == "text"
            ).strip()

            # Strip potential markdown blocks if LLM ignored instructions
            if text.startswith("```"):
                text = re.sub(r"^```json\s*|\s*```$", "", text, flags=re.MULTILINE)

            return json.loads(text)
        except Exception as e:
            last_err = e
            print(f"  [insight] attempt {attempt + 1} failed: {e}", file=sys.stderr)
    print(f"  [insight] API error: {last_err}", file=sys.stderr)
    return None


# ── Public entry point ─────────────────────────────────────────────────────

def generate_insights_for_all_qs(
    rel: pd.DataFrame,
    soa_rel: pd.DataFrame,
    aggregates: dict,
    skip_llm: bool = False,
    *,
    report_slug: str = "",
) -> tuple[dict, dict]:
    """
    Return (insights_dict, expert_insights_dict) for all 14 Q sections.
    """
    _load_env()
    api_key = os.getenv("ANTHROPIC_API_KEY")

    if os.getenv("INSIGHTS_SKIP_LLM") == "1":
        skip_llm = True

    manual = _load_manual()

    if skip_llm or not api_key:
        reason = "skip_llm=True" if skip_llm else "ANTHROPIC_API_KEY not set"
        print(f"  [insight] {reason} — skipping LLM insights")
        # Return fallback structures
        return {q_id: None for q_id, *_ in Q_SPECS}, {}

    cache = _load_cache()
    plain_results: dict = {}
    expert_results: dict = {}
    hits = 0
    misses = 0
    pending = []
    t0 = time.time()

    # Knowledge-base context for this report — only articles matching the
    # months present in the data (July report → rows with Month == 7).
    if "created_date" in rel.columns and len(rel):
        _dts = pd.to_datetime(rel["created_date"], errors="coerce").dropna()
        months = {int(d.month) for d in _dts}
        period = _period_label(_dts)
    else:
        months = set()
        period = ""
    kb_rows = _load_kb_rows(months)
    if kb_rows:
        print(f"  [insight] KB context: {len(kb_rows)} article(s) for month(s) "
              f"{sorted(months)}")

    for q_id, title, sampler, scope in Q_SPECS:
        frame = soa_rel if scope == "soa_rel" else rel
        try:
            samples = sampler(frame, aggregates)
        except Exception as e:
            print(f"  [insight] {q_id} sampling failed: {e}", file=sys.stderr)
            samples = []

        agg_for_q = _scrub_mt_codes(aggregates.get(q_id, {}))
        payload = {"aggregate": agg_for_q, "samples": samples,
                   "knowledge_base": kb_rows, "period": period}
        # Include a version/schema flag in the hash so refactors trigger a rebuild
        key = _hash_payload({"model": MODEL_ID, "payload": payload, "title": title, "schema": "v4-kb-period"})

        cached = cache.get(q_id)
        if cached and cached.get("hash") == key and cached.get("expert"):
            expert_results[q_id] = cached["expert"]
            # Extract first finding as plain text for the legacy bubble
            findings = cached["expert"].get("findings", [])
            plain_results[q_id] = findings[0].get("html", "") if findings else ""
            hits += 1
            continue

        # Reserve the question's position so cache hits and misses retain
        # the report's original question order.
        expert_results[q_id] = None
        plain_results[q_id] = None
        pending.append((q_id, key, title, payload))

    if pending:
        with ThreadPoolExecutor(max_workers=4) as pool:
            requests = [
                pool.submit(_call_claude, title, payload, api_key, report_slug, q_id)
                for q_id, _, title, payload in pending
            ]
            for (q_id, key, _, _), request in zip(pending, requests):
                structured = request.result()
                if structured:
                    cache[q_id] = {"hash": key, "expert": structured}
                    expert_results[q_id] = structured
                    findings = structured.get("findings", [])
                    plain_results[q_id] = findings[0].get("html", "") if findings else ""
                    misses += 1
                else:
                    cache.pop(q_id, None)

    _save_cache(cache)
    
    # Write to expert_insights.json
    total_relevant = len(rel)
    header = {
        "_comment": f"Expert analyst panels — auto-generated by insights.py ({total_relevant:,} relevant rows). Re-run build_data.py to refresh."
    }
    final_expert = {**header, **expert_results}
    
    out_path = _PROJECT_DIR / "dashboard" / "expert_insights.json"
    try:
        out_path.write_text(json.dumps(final_expert, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"  [insight] updated {out_path.name}")
    except Exception as e:
        print(f"  [insight] failed to write expert_insights.json: {e}", file=sys.stderr)

    print(f"  [insight] {hits} cache hits, {misses} API calls, "
          f"{time.time() - t0:.1f}s")
    
    return plain_results, expert_results

