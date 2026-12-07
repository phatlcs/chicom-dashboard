"""Operator-only monthly report pipeline. Run via backend/report_worker.py.

Example:
    python backend/report_worker.py backend/official_report.py 2026-11 --insights

Pass --macro evidence.json to add supplied evidence under each question.
The JSON object maps Q1 through Q14 to macroRealityEvidence and
relevantFactsForBoost text.
"""

import argparse
import calendar
import json
import re
from datetime import date
from pathlib import Path

from generate_range import ROOT, generate_report, macro_assignment, write_report_html


def load_macro_evidence(path):
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Macro evidence must be keyed by question.")
    questions = [f"Q{i}" for i in range(1, 15)]
    if set(data) != set(questions):
        raise ValueError("Macro evidence must include Q1 through Q14.")
    fields = ("macroRealityEvidence", "relevantFactsForBoost")
    for question in questions:
        entry = data[question]
        if not isinstance(entry, dict) or any(
            not isinstance(entry.get(field), str) or not entry[field].strip()
            for field in fields
        ):
            raise ValueError(f"{question} needs macroRealityEvidence and relevantFactsForBoost text.")
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("month", metavar="YYYY-MM")
    parser.add_argument("--insights", action="store_true", help="Send sampled posts and aggregates to Claude. API charges apply.")
    parser.add_argument("--macro", metavar="EVIDENCE_JSON", type=Path, help="Embed supplied macro evidence and Boost facts under Q1 through Q14.")
    parser.add_argument("--macro-only", action="store_true", help="Apply --macro to an existing report without regenerating it.")
    parser.add_argument("--output-dir", type=Path, default=Path(ROOT) / "nextjs" / "public")
    args = parser.parse_args()
    try:
        if not re.fullmatch(r"\d{4}-\d{2}", args.month):
            raise ValueError("Month must use YYYY-MM.")
        start = date.fromisoformat(f"{args.month}-01")
        end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        evidence = load_macro_evidence(args.macro) if args.macro else None
        if args.macro_only and (evidence is None or args.insights):
            raise ValueError("--macro-only requires --macro and cannot be combined with --insights.")
    except (ValueError, OSError) as error:
        parser.error(str(error))

    slug = f"{calendar.month_abbr[start.month].lower()}-{start.year}"
    if args.macro_only:
        report = args.output_dir / f"{slug}.html"
        try:
            html = report.read_text(encoding="utf-8")
            assignment = macro_assignment(evidence)
            pattern = r"^window\.(?:Explainability|ReportMacroEvidence) = (?:\{[^\n]*\};|\{\n.*?^\};)$"
            html, count = re.subn(pattern, lambda _: assignment, html, count=1, flags=re.M | re.S)
            if not count:
                html, count = re.subn(r"^window\.ExpertInsights = .*;$", lambda m: m[0] + "\n" + assignment, html, count=1, flags=re.M)
            if not count:
                raise ValueError("Could not locate the report's embedded insights.")
            write_report_html(report, html)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        print(f"Published {report}")
        return
    report, _ = generate_report(
        start.isoformat(), end.isoformat(), slug,
        with_insights=args.insights, require_insights=args.insights,
        out_dir=args.output_dir, macro_evidence=evidence,
    )
    print(f"Published {report}")


if __name__ == "__main__":
    main()
