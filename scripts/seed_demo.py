"""Fill a DB with a realistic fake interview so the viewer has something to show.
Usage: DATABASE_URL=... python scripts/seed_demo.py
"""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "Backend"), str(ROOT / "sdk" / "python")]
from backend_AUDIT.store import Store  # noqa: E402
from mnemos_audit import Audit  # noqa: E402

store = Store()


def make(module):
    a = Audit()
    a.configure(module, code_version="a1b2c3d", spool_dir=ROOT / ".audit_spool" / "demo", pseudo_key="demo",
                transport=lambda u, h, b: (200, store.ingest(json.loads(b)["records"])), autodrain=False,
                build_manifest={module: "a1b2c3d", "ai_core": "1.4.0", "rubric": "dsa_verbal@r4"})
    return a


m05, m13 = make("M05"), make("M13")
with m05.trace("interview", session_ref="demo-session-1", subject="priya@college.edu"):
    with m05.span("round-1"):
        picks = [("q17", [("q18", .61, "less informative"), ("q22", .55, "asked 2 turns ago")]),
                 ("q31", [("q30", .58, "topic already covered")])]
        for q, (pick, alts) in enumerate(picks):
            with m05.decision_scope("M05.select_next_question") as d:
                d.inputs(summary={"ability": round(.4 + q * .15, 2), "std_error": round(.31 - q * .05, 2),
                                  "covered": q + 1}, refs=[f"bank:{pick}"])
                d.alternatives(alts)
                d.chosen(pick, method="rule", rules_fired=["max_info", "freshness>0.6"])
                d.output("question", pick)
        with m13.decision_scope("M13.score_answer", rubric_version="dsa_verbal@r4") as d:
            d.inputs(summary={"question": "q17", "answer_chars": 412})
            reply = {"usage": {"input_tokens": 812, "output_tokens": 240}, "stop_reason": "end_turn"}
            m13.llm_call(call=lambda: reply,
                                provider="anthropic", model="claude-sonnet-5-5", purpose="m13.evaluate",
                                messages=[{"role": "user", "content": "score this answer"}],
                                validate=[lambda r: True], dimension_order_seed=7)
            d.version(model="claude-sonnet-5-5", prompt_hash="9f2c41ab")
            d.alternatives([(2, None, "answer misses edge cases"), (4, None, "no complexity analysis")])
            d.chosen(3, method="model", confidence=.74, rules_fired=["rubric:dsa_verbal"])
            d.evidence([{"artifact": "answer-1", "start": 40, "end": 112}])
            d.output("score", "sc-1")
        m13.check("m13.score_has_evidence", True, severity="P1")
        m13.check("m13.ensemble_diverse", False, severity="P1",
                  detail={"spread_levels": 0, "note": "all members agreed exactly (suspicious)"})
        m05.event("no_asr_fallback_needed", type="degradation", level="warn", upstream="M11")

with m05.trace("gd", session_ref="demo-session-2", subject="rahul@college.edu"):
    with m05.decision_scope("M14.allocate_turn") as d:
        d.inputs(summary={"speakers": 4, "talk_share": [.52, .21, .15, .12]})
        d.chosen("participant-4", method="rule", rules_fired=["fairness:least_talk_time"])
m05.flush()
m13.flush()
print("seeded", store.count(), "ledger records")
