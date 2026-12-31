import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent))
import debate  # noqa: E402
import summary  # noqa: E402
from test_page import EVIL  # noqa: E402
from test_runs import REAL, FakeLLM, home, run, sheet_file  # noqa: E402, F401


def make(home, monkeypatch, *args):  # noqa: F811
    monkeypatch.setattr(sys, "argv", ["summary.py", *args])
    summary.main()
    return (home / "runs/summary.html").read_text(encoding="utf-8")


def debated(home, monkeypatch, ticker, chance, **llm):  # noqa: F811
    run(monkeypatch, FakeLLM(prob_beats_12m=chance, **llm), sheet_file(home, {**REAL, "ticker": ticker}))


def edit(home, ticker, change):  # noqa: F811
    path = next((home / "runs").glob(f"{ticker}-*")) / "debate.json"
    state = json.loads(path.read_text())
    change(state)
    path.write_text(json.dumps(state))


def test_every_run_is_on_the_page_best_first(home, monkeypatch):  # noqa: F811
    for ticker, chance in (("LOW", 0.3), ("HIGH", 0.7), ("MID", 0.5)):
        debated(home, monkeypatch, ticker, chance)
    with pytest.raises(RuntimeError):
        debated(home, monkeypatch, "HALF", 0.5, fail_on=[6])
    out = make(home, monkeypatch)
    assert "1 of 3 debates expect the stock to beat SPY" in out
    assert "4 debates on 4 stocks: 1 beats, 1 lags, 1 no edge, 1 without a verdict" in out
    table = out[out.index('id="all"'):out.index("No verdict yet")]
    assert re.findall(r'transcript.html">(\w+)<', table) == ["HIGH", "MID", "LOW"]
    assert "7 of 16 speeches" in out and "--resume HALF-" in out
    for link in re.findall(r'href="([^"]+)"', out):
        assert (home / "runs" / link).exists()


def test_runs_from_before_times_and_comparisons_were_kept(home, monkeypatch):  # noqa: F811
    debated(home, monkeypatch, "OLD", 0.6)
    edit(home, "OLD", lambda s: [s.pop(k) for k in ("seconds", "baseline", "options", "follow_ups", "cost")])
    out = make(home, monkeypatch)
    assert "OLD" in out and 'data-l="Time" class="n" data-v=""></td>' in out


def test_a_damaged_run_is_named_and_the_rest_still_shown(home, monkeypatch):  # noqa: F811
    debated(home, monkeypatch, "GOOD", 0.6)
    (home / "runs/BAD-20260101-000000").mkdir()
    (home / "runs/BAD-20260101-000000/debate.json").write_text("{")
    out = make(home, monkeypatch)
    assert "BAD-20260101-000000" in out and "1 of 1 debates" in out


def test_outcomes_appear_once_scored(home, monkeypatch):  # noqa: F811
    debated(home, monkeypatch, "DONE", 0.6)
    assert "What happened" not in make(home, monkeypatch)
    name = next((home / "runs").glob("DONE-*")).name
    debate.RESULTS.write_text(json.dumps({"run": name, "months": 3, "beat": True}) + "\n" + json.dumps({"run": name, "months": 6, "beat": False}) + "\n")
    assert "beat over 3 months, lagged over 6 months" in make(home, monkeypatch)


def test_text_from_outside_cannot_run_as_code(home, monkeypatch):  # noqa: F811
    debated(home, monkeypatch, "EVIL", 0.6, reasoning=EVIL, would_change_my_mind=EVIL)

    def change(state):
        state["model"] = state["sheet"]["name"] = state["sheet"]["as_of"] = EVIL
    edit(home, "EVIL", change)
    out = make(home, monkeypatch)
    assert out.count("<script") == 1 and "<img" not in out and out.count("&lt;script&gt;") >= 4


def test_nothing_to_show(home, monkeypatch):  # noqa: F811
    with pytest.raises(SystemExit, match="No debates"):
        make(home, monkeypatch)


def test_start_times():
    assert summary.started(Path("BRK-B-20261231-104435-2")) == datetime(2026, 12, 31, 10, 44, 35)
