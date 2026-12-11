"""
The story of a run (the .txt report and the dashboard map): the trigger, the decision with its commands and the
Twin's answer, in simulation time, inside the scenario's zones; other zones only counted.
Run: python -m pytest brain/tests -q
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "..", "src"), os.path.join(HERE, "..")]

from citybrain.brain import Brain  # noqa: E402
from citybrain.config import load_config  # noqa: E402
from citybrain.contracts import set_mock_extensions  # noqa: E402
from citybrain.scenario import ScenarioRunner, load_scenarios  # noqa: E402
from citybrain.story import StoryBuilder  # noqa: E402


def _run(tmp_path, sid):
    cfg = load_config(None, {"source": "mock", "guardian": {"mode": "mock"}, "logs": {"dir": str(tmp_path)}})
    b = Brain(cfg)
    try:
        r = ScenarioRunner(b, load_scenarios()[sid], drive=True)
        return r, r.run(timeout_s=180)
    finally:
        b.stop()
        b.audit.close()
        set_mock_extensions(False)


def test_junction_crash_story_reads_in_order(tmp_path):
    r, res = _run(tmp_path, "TR02")
    assert res["verdict"] == "PASS", res["checks"]
    lines = r.story.view()["lines"]
    first = next(x for x in lines if x["kind"] != "system")         # (a fresh Brain first logs "mock Twin connected")
    assert first["kind"] == "trigger" and first["t"] == 60 and "z1-tc1" in first["text"]
    assert lines[0]["kind"] in ("trigger", "system")
    assert [x["n"] for x in lines] == list(range(1, len(lines) + 1))
    assert all(x["zone"] in (None, "zone-1", "zone-5") for x in lines)        # other zones are background only
    ts = [x["t"] for x in lines]
    assert ts == sorted(ts)
    cmds = [c for x in lines if x["kind"] == "decision" for c in x["commands"]]
    assert any(c["tool"] == "dispatch" and c["twin"] == "done" for c in cmds)
    assert any(c["device"] == "z1-tc1" and c["state"] == "red_restriction" and c["twin"] == "done" for c in cmds)
    rep = open(res["report"], encoding="utf-8").read()
    assert "WHAT HAPPENED, STEP BY STEP" in rep and "TRIGGER    traffic accident in zone-1" in rep
    assert "→ dispatch medical emergency to zone-1" in rep and "Twin: done" in rep


def test_conflict_and_refused_command_are_in_the_story(tmp_path):
    r, res = _run(tmp_path, "CF01")
    assert res["verdict"] == "PASS"
    kinds = [x["kind"] for x in r.story.view()["lines"]]
    assert "conflict" in kinds
    c = next(x for x in r.story.view()["lines"] if x["kind"] == "conflict")
    assert "axis priority" in c["rule"] and c["device"] in ("z2-tc1", "z2-tc2")
    r, res = _run(tmp_path, "SY03")
    cmds = [c for x in r.story.view()["lines"] for c in x.get("commands") or []]
    assert any(c["twin"].startswith("refused") for c in cmds)


def test_a_story_can_be_rebuilt_from_the_jsonl_log(tmp_path):
    import json
    r, res = _run(tmp_path, "TR02")
    sb = StoryBuilder(load_scenarios()["TR02"])
    with open(res["log"], encoding="utf-8") as f:
        for line in f:
            sb.feed(json.loads(line))
    live, again = r.story.view()["lines"], sb.view()["lines"]
    assert sorted(x["kind"] for x in again) == sorted(x["kind"] for x in live)   # (times come from the records then)
    cmd = lambda ls: sorted(c["text"] + c["twin"] for x in ls for c in x.get("commands") or [])
    assert cmd(again) == cmd(live)
