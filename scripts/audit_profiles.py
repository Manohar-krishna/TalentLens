"""Check an offline TalentLens build and reproduce the recruiter demo counts."""

import argparse
import json
import re
from collections import Counter
from pathlib import Path

import duckdb

RAG = re.compile(r"\brag\b")


def check_evidence(db):
    """Verify the quote at every stored path, including repeated passages."""
    counts = db.execute("""
        SELECT e.kind, count(*), count(DISTINCT e.text_key),
               count(*) FILTER (
                   WHERE json_extract_string(p.raw, e.source_path) IS DISTINCT FROM e.body
                      OR sha256(e.body) IS DISTINCT FROM e.text_key
               )
        FROM evidence e LEFT JOIN profiles p USING (kind, profile_id)
        GROUP BY e.kind ORDER BY e.kind
    """).fetchall()
    errors = 0
    for kind, rows, unique, invalid in counts:
        print(
            f"{kind} evidence: {rows} rows, {unique} distinct texts, {invalid} path/hash errors"
        )
        errors += invalid
    return errors


def audit_candidates(db):
    """Compare profile keys and filters, then run the README and control searches."""
    counts = Counter()
    fields = (
        "eligible",
        "tags",
        "history",
        "both",
        "union",
        "aligned tags",
        "aligned overlap",
    )
    searches = {days: Counter(dict.fromkeys(fields, 0)) for days in (30, 15)}
    query = db.execute("""
        SELECT p.profile_id, p.raw, c.work_mode, c.notice_days, p.raw->>'candidate_id'
        FROM profiles p LEFT JOIN candidates c USING (profile_id)
        WHERE p.kind = 'candidate'
    """)
    while batch := query.fetchmany(512):
        for profile_id, raw, mode, days, sql_id in batch:
            row = json.loads(raw)
            signals = row.get("redrob_signals", row.get("Candidate_signals"))
            counts["candidates"] += 1
            counts["key/filter mismatches"] += (
                profile_id != sql_id
                or profile_id != row["candidate_id"]
                or mode != signals["preferred_work_mode"]
                or days != signals["notice_period_days"]
            )
            salary = signals["expected_salary_range_inr_lpa"]
            inverted = salary["min"] > salary["max"]
            early = signals["last_active_date"] < signals["signup_date"]
            counts["salary min above max"] += inverted
            counts["last active before signup"] += early
            counts["either data warning"] += inverted or early
            roles = [job["description"] for job in row["career_history"]]
            counts["profiles with repeated text"] += len(roles) > len(set(roles))
            if mode not in ("remote", "flexible") or days is None or days > 30:
                continue
            skills = {s["name"].casefold() for s in row["skills"]}
            history = " ".join(roles).casefold()
            tags = {"rag", "vector search"} <= skills
            aligned = {"rag", "semantic search"} <= skills
            work = bool(RAG.search(history)) and "semantic search" in history
            for limit, result in searches.items():
                if days <= limit:
                    result["eligible"] += 1
                    result["tags"] += tags
                    result["history"] += work
                    result["both"] += tags and work
                    result["union"] += tags or work
                    result["aligned tags"] += aligned
                    result["aligned overlap"] += aligned and work

    for label, n in counts.items():
        print(f"{label}: {n}")
    if counts["candidates"]:
        for limit, result in searches.items():
            print(f"notice <= {limit}:", dict(result))
    return counts["key/filter mismatches"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "database", nargs="?", type=Path, default=Path("build/profiles-v1.duckdb")
    )
    args = parser.parse_args()
    with duckdb.connect(str(args.database), read_only=True) as db:
        profiles = db.execute(
            "SELECT kind, count(*) FROM profiles GROUP BY kind ORDER BY kind"
        ).fetchall()
        if not profiles:
            parser.error("no profiles in this database")
        print("profiles:", dict(profiles))
        errors = check_evidence(db) + audit_candidates(db)
    if errors:
        raise SystemExit(f"{errors} consistency error(s)")


if __name__ == "__main__":
    main()
