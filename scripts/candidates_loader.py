"""Stream schema-validated candidate records alongside their original JSON."""

import json
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft7Validator, ValidationError


@dataclass
class CandidateRecord:
    raw: str
    normalized: dict


def _reject_constant(token: str):
    raise ValueError(f"{token} is not a JSON number")


def load_candidates(path: str | Path) -> Iterator[CandidateRecord]:
    """Yield valid rows. Report errors to stderr, then raise ValueError at EOF if any failed."""
    schema_path = Path(__file__).with_name("candidate_schema.json")
    with schema_path.open(encoding="utf-8") as schema_file:
        schema = json.load(schema_file)
    validator = Draft7Validator(schema, format_checker=Draft7Validator.FORMAT_CHECKER)
    first_lines = {}
    invalid = 0
    with Path(path).open("rb") as source:
        for line_number, line in enumerate(source, 1):
            try:
                raw = line.decode("utf-8").rstrip("\r\n")
                candidate = json.loads(raw, parse_constant=_reject_constant)
                if isinstance(candidate, dict) and "redrob_signals" in candidate:
                    if "Candidate_signals" in candidate:
                        raise ValueError("both redrob_signals and Candidate_signals are present")
                    candidate["Candidate_signals"] = candidate.pop("redrob_signals")
                validator.validate(candidate)
                candidate_id = candidate["candidate_id"]
                if candidate_id in first_lines:
                    first = first_lines[candidate_id]
                    raise ValueError(f"duplicate {candidate_id} (first on line {first})")
                first_lines[candidate_id] = line_number
            except (ValueError, ValidationError) as error:
                if isinstance(error, ValidationError):
                    reason = f"{error.json_path}: {error.message}"
                else:
                    reason = str(error)
                print(f"{path}:{line_number}: {reason}", file=sys.stderr)
                invalid += 1
                continue
            yield CandidateRecord(raw, candidate)
    if invalid:
        raise ValueError(f"{path}: {invalid} invalid candidate record(s)")
