"""Build the offline TalentLens profile and evidence database."""

import argparse
import os
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory

import duckdb

from candidate_loader import load_candidates


def insert_candidates(db, path: Path) -> None:
    records = load_candidates(path)
    while batch := list(islice(records, 512)):
        profiles = []
        filters = []
        for record in batch:
            candidate_id = record.normalized["candidate_id"]
            signals = record.normalized["Candidate_signals"]
            profiles.append((candidate_id, record.raw))
            filters.append((candidate_id, signals["preferred_work_mode"], signals["notice_period_days"]))
        db.executemany("INSERT INTO profiles VALUES ('candidate', ?, ?)", profiles)
        db.executemany("INSERT INTO candidates VALUES (?, ?, ?)", filters)


def build_profiles(target: Path, candidates: Path | None, players: Path | None) -> None:
    if target.exists():
        raise FileExistsError(f"Choose a fresh build filename; {target} already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as staging:
        database = Path(staging) / "profiles.duckdb"
        with duckdb.connect(str(database)) as db:
            db.execute("""
                BEGIN TRANSACTION;
                CREATE TABLE profiles (
                    kind VARCHAR, profile_id VARCHAR CHECK (length(trim(profile_id)) > 0),
                    raw JSON NOT NULL, PRIMARY KEY (kind, profile_id)
                );
                CREATE TABLE candidates (profile_id VARCHAR PRIMARY KEY, work_mode VARCHAR, notice_days INTEGER);
            """)
            if candidates is not None:
                insert_candidates(db, candidates)
            if players is not None:
                db.execute("""
                    INSERT INTO profiles
                    SELECT 'player', json_extract_string(json, '$.player_id'), json
                    FROM read_ndjson_objects(?)
                """, [str(players)])
            db.execute("""
                CREATE TABLE players (
                    profile_id VARCHAR PRIMARY KEY, position VARCHAR, foot VARCHAR, season VARCHAR,
                    minutes INTEGER CHECK (minutes >= 0)
                );
                INSERT INTO players
                SELECT profile_id, lower(raw->>'position'), lower(raw->>'foot'), raw->>'season',
                       CAST(raw->>'minutes' AS INTEGER)
                FROM profiles WHERE kind = 'player';

                CREATE TABLE evidence (
                    kind VARCHAR, profile_id VARCHAR, source_path VARCHAR,
                    body VARCHAR NOT NULL, text_key VARCHAR NOT NULL,
                    PRIMARY KEY (kind, profile_id, source_path)
                );
                INSERT INTO evidence
                WITH passages AS (
                    SELECT p.kind, p.profile_id, '$.career_history[' || j.key || '].description' AS path,
                           j.value->>'description' AS body
                    FROM profiles p, LATERAL json_each(p.raw, '$.career_history') j
                    WHERE p.kind = 'candidate'
                    UNION ALL
                    SELECT p.kind, p.profile_id, '$.reports[' || j.key || '].text' AS path,
                           j.value->>'text' AS body
                    FROM profiles p, LATERAL json_each(p.raw, '$.reports') j
                    WHERE p.kind = 'player'
                )
                SELECT kind, profile_id, path, body, sha256(body) FROM passages WHERE length(trim(body)) > 0;
                COMMIT;
            """)
        # Publish the closed database atomically. A concurrent build cannot overwrite it.
        os.link(database, target)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidates", type=Path, help="candidate JSONL (default input: candidates.jsonl)")
    parser.add_argument("--players", type=Path, help="optional player JSONL")
    parser.add_argument("--output", type=Path, default=Path("build/profiles-v1.duckdb"))
    args = parser.parse_args()
    if args.candidates is None and args.players is None:
        args.candidates = Path("candidates.jsonl")
    try:
        build_profiles(args.output, args.candidates, args.players)
    except (ValueError, OSError, duckdb.Error) as error:
        parser.exit(1, f"{error}\n")
    print(f"Built {args.output}")


if __name__ == "__main__":
    main()
