"""Stdlib-only separate-verifier grader for AndroidWorld tasks.

Reads the sidecar-collected score payload (`--score-file`) and, for IR answer tasks,
the agent's answer artifact (`--answer-file`). Writes a valid numeric score in
[0.0, 1.0] to `--out` ONLY when grading succeeds; otherwise exits non-zero without
leaving `--out` on disk.
"""

from __future__ import annotations

import argparse
import datetime
import difflib
import json
import math
import sys
from pathlib import Path
from typing import Any

DATE_FORMAT = "%B %d %Y"
MIN_DIFF_SIMILARITY = 0.9
VALID_MATCH_TYPES = frozenset({"STRING_MATCH", "NUMBER_MATCH", "DATE_MATCH", "TIME_MATCH"})


def _fuzzy_match(text1: str, text2: str, ignore_case: bool = True) -> bool:
    if text1 is None or text2 is None:
        return False
    s1, s2 = str(text1), str(text2)
    if ignore_case:
        s1, s2 = s1.lower(), s2.lower()
    return difflib.SequenceMatcher(None, s1, s2).ratio() >= MIN_DIFF_SIMILARITY


def _validate_match_types(match_types: Any) -> list[str]:
    if not isinstance(match_types, list) or not all(isinstance(m, str) for m in match_types):
        raise ValueError(f"match_types must be a list of strings, got {match_types!r}")
    for m in match_types:
        if m not in VALID_MATCH_TYPES:
            raise ValueError(f"Unknown match_type: {m!r}")
    if len(match_types) > 2:
        raise ValueError(f"Unsupported combined match types: {match_types!r}")
    if len(match_types) == 2 and match_types != ["DATE_MATCH", "TIME_MATCH"]:
        raise ValueError(f"Unsupported combined match types: {match_types!r}")
    return match_types


def _cast_answers_to_type(match_types: list[str], answers: list[Any]) -> list[Any]:
    if not match_types:
        return [str(a) for a in answers]
    if match_types == ["STRING_MATCH"]:
        return [str(a) for a in answers]
    if match_types == ["NUMBER_MATCH"]:
        out = []
        for a in answers:
            if isinstance(a, bool):
                raise ValueError(f"Invalid numeric answer: {a!r}")
            val = float(a)
            if not math.isfinite(val):
                raise ValueError(f"Non-finite numeric answer: {a!r}")
            out.append(val)
        return out
    if match_types == ["DATE_MATCH"]:
        return [datetime.datetime.strptime(str(a), DATE_FORMAT).date() for a in answers]
    if match_types == ["TIME_MATCH"]:
        return [datetime.datetime.strptime(str(a), "%H:%M").time() for a in answers]
    if match_types == ["DATE_MATCH", "TIME_MATCH"]:
        return [datetime.datetime.strptime(str(a), DATE_FORMAT + " %H:%M") for a in answers]
    raise ValueError(f"Unsupported match types: {match_types!r}")


def _validate_state_score(payload: dict[str, Any]) -> float:
    if "score" not in payload:
        raise ValueError("Missing 'score' in state payload")
    score = payload["score"]
    if isinstance(score, bool) or not isinstance(score, (int, float)):
        raise ValueError(f"Invalid score type: {type(score).__name__} ({score!r})")
    score_f = float(score)
    if not math.isfinite(score_f) or not (0.0 <= score_f <= 1.0):
        raise ValueError(f"Score out of [0.0, 1.0] or non-finite: {score_f!r}")
    return score_f


def _grade_answer_payload(payload: dict[str, Any], answer_path: Path) -> float:
    match_types = _validate_match_types(payload.get("match_types"))

    tolerance = payload.get("tolerance")
    if tolerance is not None:
        if isinstance(tolerance, bool) or not isinstance(tolerance, (int, float)):
            raise ValueError(f"Invalid tolerance: {tolerance!r}")
        tolerance = float(tolerance)
        if not math.isfinite(tolerance):
            raise ValueError(f"Non-finite tolerance: {tolerance!r}")

    raw_expected = payload.get("expected_answers")
    if not isinstance(raw_expected, list):
        raise ValueError(f"expected_answers must be a list, got {type(raw_expected).__name__}")
    expected_answers = _cast_answers_to_type(match_types, raw_expected)

    if not answer_path.is_file():
        return 0.0
    agent_answer = answer_path.read_text(encoding="utf-8", errors="replace").strip()
    if not agent_answer:
        return 0.0

    answers = [part.strip() for part in agent_answer.split(",")]
    try:
        type_cast_answers = _cast_answers_to_type(match_types, answers)
    except ValueError:
        return 0.0

    if "STRING_MATCH" in match_types:
        comparator = _fuzzy_match
    elif "NUMBER_MATCH" in match_types and tolerance is not None:
        comparator = lambda x, y: abs(x - y) < tolerance
    else:
        comparator = lambda x, y: x == y

    if len(type_cast_answers) != len(expected_answers):
        return 0.0
    matched = all(
        any(comparator(x, y) for y in expected_answers)
        for x in type_cast_answers
    )
    return 1.0 if matched else 0.0


def grade(score_file: Path, answer_file: Path, out_file: Path) -> float:
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.unlink(missing_ok=True)

    if not score_file.is_file():
        raise RuntimeError(f"Collected score file missing: {score_file}")
    try:
        payload = json.loads(score_file.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Invalid JSON in score file {score_file}: {exc}") from exc

    if not isinstance(payload, dict):
        raise RuntimeError(f"Score payload must be a JSON object, got {type(payload).__name__}")
    if payload.get("error"):
        raise RuntimeError(f"Score payload reported error: {payload['error']}")

    mode = payload.get("mode")
    if mode == "state":
        score = _validate_state_score(payload)
    elif mode == "answer":
        score = _grade_answer_payload(payload, answer_file)
    else:
        raise RuntimeError(f"Missing or unknown grading mode: {mode!r}")

    out_file.write_text(f"{score}\n", encoding="utf-8")
    return score


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--score-file", required=True)
    parser.add_argument("--answer-file", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    try:
        score = grade(Path(args.score_file), Path(args.answer_file), Path(args.out))
    except Exception as exc:  # noqa: BLE001
        print(f"[aw-grade] ERROR: {exc}", file=sys.stderr)
        return 1
    print(json.dumps({"score": score}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
