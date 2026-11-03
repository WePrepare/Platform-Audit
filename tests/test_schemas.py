import json
import sys
import tomllib
from pathlib import Path

import mnemos_audit
import pytest
from backend_AUDIT import __version__ as backend_version
from backend_AUDIT.schemas import MODELS, RECORD
from mnemos_audit.testing import AuditSpy
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
EXAMPLES = sorted((ROOT / "schemas" / "examples").glob("*.json"))


@pytest.mark.parametrize("p", EXAMPLES, ids=lambda p: p.stem)
def test_golden_examples_validate(p):
    data = json.loads(p.read_text())
    MODELS[p.stem].model_validate(data)
    if p.stem != "issue":
        assert RECORD.validate_python(data).record == p.stem


def test_every_model_has_an_example():
    assert {p.stem for p in EXAMPLES} == set(MODELS) - {"ingest_request"}


def test_exported_json_schemas_are_current():
    import export_schemas
    for fn, text in export_schemas.render().items():
        on_disk = (ROOT / "schemas" / fn).read_text(encoding="utf-8")
        assert on_disk == text, f"stale {fn}: rerun scripts/export_schemas.py"


def test_unknown_fields_survive_and_future_major_rejected():
    ev = json.loads((ROOT / "schemas/examples/event.json").read_text())
    assert RECORD.validate_python({**ev, "new_field": 1}).model_dump()["new_field"] == 1
    with pytest.raises(ValidationError):
        RECORD.validate_python({**ev, "schema_version": "2"})


def test_version_parity():
    mod = json.loads((ROOT / "module.json").read_text())["version"]
    root = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    sdk = tomllib.loads((ROOT / "sdk/python/pyproject.toml").read_text())["project"]["version"]
    assert {mod, root, sdk, backend_version, mnemos_audit.__version__} == {mod}


def test_sdk_output_conforms_to_server_schema(make_audit):
    a = make_audit()
    with AuditSpy(a) as spy:
        with a.trace("interview", session_ref="s1", subject="stu-1"):
            with a.span("work"):
                with a.decision_scope("M13.score", rubric_version="r4") as d:
                    d.inputs(summary={"n": 1}, refs=["x"], snapshot={"a": 1})
                    d.alternatives([("2", 0.2, "weaker"), {"option": "4"}])
                    d.chosen(3, method="model", rules_fired=["r"], confidence=0.8)
                    d.evidence([{"artifact": "a", "start": 0, "end": 3}])
                    d.output("score", "sc-1")
                    a.llm_call(call=lambda: {"usage": {"input_tokens": 3, "output_tokens": 4}},
                               provider="p", model="m", messages=[{"role": "user", "content": "hi"}],
                               purpose="t", validate=[lambda r: True], dimension_order_seed=3)
                a.check("c", True, severity="P1")
    assert {r["record"] for r in spy.records} == {"trace", "event", "decision", "llm_call", "check"}
    for r in spy.records:
        RECORD.validate_python(r)
