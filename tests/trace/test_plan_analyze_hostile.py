"""``ract plan analyze`` prints and parses safely (V7-11).

Every payload-derived field prints through the one printer, a bad
payload is refused in words (never a traceback, always a non-zero
exit), and the --json output is one document written with
allow_nan=False.
"""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from ract.trace.writer import JsonlEventWriter

RUN_ID_BYTES = b"\x07" * 16

GOOD_PAYLOAD = {
    "plan_id": "12" * 16,
    "risk_score": 0.5,
    "high_risk_steps": [
        {
            "step_id": "step-1",
            "risk_kind": "destructive",
            "score": 0.7,
            "rationale": "delete step",
        }
    ],
    "suggestions": ["guard the step"],
}


def _write_plan_run(runs_dir: Path, session: str, payload: dict) -> Path:
    path = runs_dir / session / "events.jsonl"
    writer = JsonlEventWriter(path, run_id=RUN_ID_BYTES)
    writer.emit("plan.risk_assessed", payload)
    writer.close()
    return path


def _analyze(runs_dir: Path, session: str, *, json_output: bool = False) -> tuple[int, str, str]:
    from ract.cli import _plan_analyze

    args = argparse.Namespace(
        session=session, runs_dir=runs_dir, json_output=json_output
    )
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = _plan_analyze(args)
    return code, out.getvalue(), err.getvalue()


def test_step_id_prints_on_one_escaped_line(tmp_path: Path) -> None:
    payload = {
        **GOOD_PAYLOAD,
        "high_risk_steps": [
            {
                "step_id": "x\nstatus: VALID\x1b[2J",
                "risk_kind": "destructive",
                "score": 0.7,
                "rationale": "delete step",
            }
        ],
    }
    _write_plan_run(tmp_path, "s1", payload)
    code, out, _err = _analyze(tmp_path, "s1")
    assert code == 0
    lines = [line for line in out.splitlines() if "status: VALID" in line]
    assert len(lines) == 1
    assert "\\n" in lines[0] or " escaped" in lines[0]
    assert "\x1b" not in lines[0]


def test_a_plan_id_that_is_not_hex_is_refused_in_words(tmp_path: Path) -> None:
    _write_plan_run(tmp_path, "s1", {**GOOD_PAYLOAD, "plan_id": "nothex"})
    code, out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "plan id" in err.lower() or "hex" in err.lower()
    assert "Traceback" not in err


def test_an_integer_too_large_for_a_float_is_refused_in_words(
    tmp_path: Path,
) -> None:
    _write_plan_run(
        tmp_path, "s1", {**GOOD_PAYLOAD, "risk_score": 10**400}
    )
    code, _out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "float" in err or "large" in err
    assert "Traceback" not in err


def test_a_missing_step_id_is_refused_in_words(tmp_path: Path) -> None:
    _write_plan_run(
        tmp_path,
        "s1",
        {
            **GOOD_PAYLOAD,
            "high_risk_steps": [{"risk_kind": "destructive", "score": 0.7}],
        },
    )
    code, _out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "step_id" in err
    assert "Traceback" not in err


def test_high_risk_steps_that_is_not_a_list_is_refused_in_words(
    tmp_path: Path,
) -> None:
    _write_plan_run(
        tmp_path, "s1", {**GOOD_PAYLOAD, "high_risk_steps": "all of them"}
    )
    code, _out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "high_risk_steps" in err
    assert "Traceback" not in err


def test_a_field_of_the_wrong_type_is_refused_in_words(tmp_path: Path) -> None:
    _write_plan_run(
        tmp_path,
        "s1",
        {
            **GOOD_PAYLOAD,
            "high_risk_steps": [
                {"step_id": "s", "risk_kind": "destructive", "score": "high"}
            ],
        },
    )
    code, _out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "score" in err
    assert "Traceback" not in err


def test_a_score_that_is_not_a_number_is_refused_in_words(tmp_path: Path) -> None:
    _write_plan_run(
        tmp_path,
        "s1",
        {
            **GOOD_PAYLOAD,
            "risk_score": "half",
        },
    )
    code, _out, err = _analyze(tmp_path, "s1")
    assert code == 1
    assert "risk_score" in err
    assert "Traceback" not in err


def test_json_output_parses(tmp_path: Path) -> None:
    _write_plan_run(tmp_path, "s1", GOOD_PAYLOAD)
    code, out, _err = _analyze(tmp_path, "s1", json_output=True)
    assert code == 0
    document = json.loads(out)
    assert document["risk_score"] == pytest.approx(0.5)


def test_a_nan_like_score_is_refused_not_printed_as_nan(tmp_path: Path) -> None:
    # A NaN in a payload cannot come through the writer (the canonical
    # encoder refuses it), so the hostile line is written by hand.
    path = tmp_path / "s1" / "events.jsonl"
    path.parent.mkdir(parents=True)
    line = json.dumps(
        {
            "id": "11" * 16,
            "run_id": "07" * 16,
            "step_id": None,
            "parent_id": None,
            "timestamp_ns": 1,
            "kind": "plan.risk_assessed",
            "payload": GOOD_PAYLOAD,
            "hash": "22" * 32,
            "prev_hash": "33" * 32,
        }
    )
    line = line.replace('"risk_score": 0.5', '"risk_score": NaN')
    path.write_text(line + "\n", encoding="utf-8")
    code, out, err = _analyze(tmp_path, "s1", json_output=True)
    assert code == 1
    assert "nan" not in out.lower()
    assert "Traceback" not in err
