"""
Import CSV or XLSX data directly into the chicom_dashboard postgres DB.
Deduplicates by post_id (ON CONFLICT DO NOTHING).

Usage: python import_data.py <filepath> [batch_label]
Output: OK:<inserted>:<skipped>:<total>  (stdout)
        ERROR:<message>                   (stderr + exit 1)
"""
import sys
import os
from pathlib import Path

import pandas as pd
import psycopg2

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from run_spam_filter import filter_posts

# Canonical column names and their accepted aliases
COL_ALIASES = {
    'post_id':     ['post_id', 'id', 'id_source'],
    'is_relevant': ['is_relevant', 'relevant'],
}
REQUIRED_COLS = {'post_id', 'group_id', 'created_date', 'content'}

def _remap_columns(df: pd.DataFrame) -> pd.DataFrame:
    """Rename aliased columns to canonical names."""
    rename = {}
    for canonical, aliases in COL_ALIASES.items():
        if canonical not in df.columns:
            for alias in aliases:
                if alias in df.columns:
                    rename[alias] = canonical
                    break
    return df.rename(columns=rename)

def apply_relevance_filter(df: pd.DataFrame) -> pd.Series:
    posts = df[['post_id', 'created_date', 'content', 'post_type']].rename(
        columns={'post_id': 'id', 'post_type': 'Type'}
    )
    tags = df.get('is_relevant', pd.Series(index=df.index, dtype=object))
    excluded = tags.astype(str).str.strip().str.lower().isin(
        {'false', '0', '0.0', 'no', 'n', 'f', 'irrelevant'}
    )
    annotated, _ = filter_posts(posts, already_irrelevant=posts['id'].isin(posts.loc[excluded, 'id']))
    return annotated['relevant']

def main():
    if len(sys.argv) < 2:
        print("Usage: import_data.py <filepath> [batch_label]", file=sys.stderr)
        sys.exit(1)

    filepath = sys.argv[1]
    batch_label = sys.argv[2] if len(sys.argv) > 2 else os.path.basename(filepath)

    # --- load file ---
    try:
        ext = os.path.splitext(filepath)[1].lower()
        if ext in ('.xlsx', '.xls'):
            df = pd.read_excel(filepath)
        else:
            # Try UTF-8 then fall back to UTF-8-sig (BOM)
            try:
                df = pd.read_csv(filepath, encoding='utf-8')
            except UnicodeDecodeError:
                df = pd.read_csv(filepath, encoding='utf-8-sig')
    except Exception as e:
        print(f"ERROR:cannot read file: {e}", file=sys.stderr)
        sys.exit(1)

    # --- remap column aliases (e.g. 'id' → 'post_id', 'relevant' → 'is_relevant') ---
    df = _remap_columns(df)

    # --- validate columns ---
    missing = REQUIRED_COLS - set(df.columns)
    if missing:
        print(f"ERROR:missing required columns: {sorted(missing)}", file=sys.stderr)
        sys.exit(1)

    # --- normalise ---
    df['post_id'] = df['post_id'].astype('string').str.strip()
    df['created_date'] = pd.to_datetime(df['created_date'], errors='coerce')

    # Map Type → post_type before optional-column defaults
    if 'Type' in df.columns and 'post_type' not in df.columns:
        df['post_type'] = df['Type']

    optional = ['master_topic', 'sub_topic', 'persona', 'sentiment', 'batch_label', 'post_type']
    for col in optional:
        if col not in df.columns:
            df[col] = None

    df['batch_label'] = df['batch_label'].fillna(batch_label)

    # Drop rows with no post_id or bad date
    df = df[df['post_id'].notna() & (df['post_id'] != '') & df['created_date'].notna()].copy()
    df['is_relevant'] = apply_relevance_filter(df)

    # --- insert ---
    try:
        conn = psycopg2.connect(dbname="chicom_dashboard", user="postgres", host="localhost")
        cur = conn.cursor()
    except Exception as e:
        print(f"ERROR:db connect failed: {e}", file=sys.stderr)
        sys.exit(1)

    inserted = skipped = errors = 0
    for _, row in df.iterrows():
        try:
            cur.execute(
                """
                INSERT INTO pooled_posts_all
                  (post_id, group_id, created_date, content,
                   master_topic, sub_topic, persona, sentiment,
                   is_relevant, batch_label, post_type)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (post_id) DO NOTHING
                """,
                (
                    str(row['post_id']),
                    str(row['group_id']) if pd.notna(row.get('group_id')) else None,
                    row['created_date'],
                    str(row['content']) if pd.notna(row.get('content')) else '',
                    str(row['master_topic']) if pd.notna(row.get('master_topic')) else None,
                    str(row['sub_topic']) if pd.notna(row.get('sub_topic')) else None,
                    str(row['persona']) if pd.notna(row.get('persona')) else None,
                    str(row['sentiment']) if pd.notna(row.get('sentiment')) else None,
                    bool(row['is_relevant']),
                    str(row['batch_label']) if pd.notna(row.get('batch_label')) else batch_label,
                    str(row['post_type']) if pd.notna(row.get('post_type')) else None,
                ),
            )
            if cur.rowcount > 0:
                inserted += 1
            else:
                skipped += 1
        except Exception as e:
            errors += 1
            if errors <= 5:
                print(f"  row error: {e}", file=sys.stderr)

    conn.commit()
    cur.close()
    conn.close()

    total = inserted + skipped
    print(f"OK:{inserted}:{skipped}:{total}:{errors}")

if __name__ == '__main__':
    main()
