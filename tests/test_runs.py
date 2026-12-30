"""Saving, resuming, budgets and the command line. No network and no API calls."""
import argparse
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))
import debate  # noqa: E402
import factsheet  # noqa: E402
import models  # noqa: E402

SHEET = json.loads((ROOT / "sheets/demo.json").read_text())
REAL = {**SHEET, "fictional": False, "ticker": "ACME", "name": "Acme Inc."}
PRICES = {"input": 1.0, "cache_write": 1.0, "cache_read": 1.0, "output": 10.0}
OPTIONS = {"judges": 1, "baseline": True, "filings": False}
SCORE = {"evidence": 6, "logic": 7, "accuracy": 8, "comment": "Fine"}


def answer(schema, **changes):
    """A valid answer to any of the app's schemas."""
    known = {**{r: SCORE for r in ("bull", "bear", "quant", "skeptic")}, "prob_beats_3m": 0.45, "prob_beats_6m": 0.5,
             "prob_beats_12m": 0.6, "reasoning": "Because.", "would_change_my_mind": "A new CFO.", **changes}
    return schema.model_validate({k: known[k] for k in schema.model_fields})


class FakeLLM(models.Meter):
    """Answers at once, charges a fixed price, and can fail on chosen calls."""

    def __init__(self, fail_on=(), cost=0.1, prices=PRICES, text="Revenue was $4.85B [F6].", **changes):
        super().__init__("fake", prices)
        self.calls, self.fail_on, self.each, self.text, self.changes = [], set(fail_on), cost, text, changes

    def ask(self, system, text, effort, schema=None, allowance=None):
        with self._lock:
            self.calls.append(SimpleNamespace(system=system, text=text, schema=schema))
            n = len(self.calls)
        if n in self.fail_on:
            raise RuntimeError("the line dropped")
        if allowance is not None and allowance < self.each:
            raise models.BudgetReached("Stopped at the budget")
        self.charge(self.each)
        if schema and "quotes" in schema.model_fields:
            return schema.model_validate({"quotes": self.changes.get("quotes", [])})
        return answer(schema, **self.changes) if schema else self.text


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(debate, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(debate, "LOG", tmp_path / "verdicts.jsonl")
    monkeypatch.setattr(debate, "RESULTS", tmp_path / "results.jsonl")
    monkeypatch.setattr(debate, "HERE", tmp_path)
    return tmp_path


def run(monkeypatch, llm, *args):
    monkeypatch.setattr(debate, "connect", lambda: llm)
    monkeypatch.setattr(sys, "argv", ["debate.py", *map(str, args)])
    debate.main()


def only_run(home):
    (folder,) = (home / "runs").iterdir()
    return folder, json.loads((folder / "debate.json").read_text())


def sheet_file(home, sheet=REAL):
    path = home / "sheet.json"
    path.write_text(json.dumps(sheet))
    return path


def test_a_stopped_debate_resumes_with_only_the_calls_it_still_needs(home, monkeypatch, capsys):
    with pytest.raises(RuntimeError, match="line dropped"):
        run(monkeypatch, FakeLLM(fail_on=[9]), sheet_file(home))  # the first call of round 3
    folder, state = only_run(home)
    assert len(state["speeches"]) == 8 and len(state["pending"]) == 3  # the other three calls were paid for and kept
    assert f"--resume {folder.name}" in capsys.readouterr().err
    assert not debate.LOG.exists()

    llm = FakeLLM()
    run(monkeypatch, llm, "--resume", folder.name)
    assert len(llm.calls) == 18 - 11
    _, state = only_run(home)
    assert len(state["speeches"]) == 16 and state["verdict"] and state["cost"] == pytest.approx(1.8)
    assert (folder / "transcript.md").exists()
    assert len(debate.LOG.read_text().splitlines()) == 1


def test_resuming_a_finished_debate_spends_nothing_and_logs_nothing_twice(home, monkeypatch):
    run(monkeypatch, FakeLLM(), sheet_file(home))
    folder, before = only_run(home)
    llm = FakeLLM()
    run(monkeypatch, llm, "--resume", folder)
    assert not llm.calls and only_run(home)[1] == before
    assert len(debate.LOG.read_text().splitlines()) == 1


def test_a_debate_cannot_be_finished_by_another_model(home, monkeypatch):
    with pytest.raises(RuntimeError):
        run(monkeypatch, FakeLLM(fail_on=[1]), sheet_file(home))
    other = FakeLLM()
    other.model = "other"
    with pytest.raises(RuntimeError, match="started with fake"):
        run(monkeypatch, other, "--resume", only_run(home)[0])


def test_sums_checked_before_a_pause_can_be_quoted_after_it():
    first = [{"round": "Opening", "speaker": r, "text": "Growth [calc: 4.85B / 4.31B = 1.125].", "flags": []} for r in debate.ROLES]
    state = {**debate.new_state(SHEET, "fake"), "speeches": first}
    speeches, _ = debate.debate(SHEET, FakeLLM(text="That 1.125 is real."), say=lambda *_: None, state=state)
    assert not any(s["flags"] for s in speeches)


def test_the_budget_stops_the_run_and_the_rest_can_be_resumed(home, monkeypatch):
    with pytest.raises(models.BudgetReached):
        run(monkeypatch, FakeLLM(), sheet_file(home), "--budget", "1")
    folder, state = only_run(home)
    assert state["cost"] <= 1 and len(state["speeches"]) == 8
    run(monkeypatch, FakeLLM(), "--resume", folder.name, "--budget", "1")
    assert only_run(home)[1]["verdict"]


def test_the_user_is_asked_for_a_budget(capsys):
    llm, replies = FakeLLM(), iter(["lots", "$3"])
    debate.set_budget(llm, None, 1.2, "a guess", lambda q: next(replies))
    assert llm.limit == 3
    out = capsys.readouterr().out
    assert "about $1.20" in out and "not an amount" in out
    debate.set_budget(llm, None, 1.2, "a guess", lambda q: "")
    assert llm.limit is None


def test_a_budget_below_the_expected_cost_asks_before_spending():
    with pytest.raises(SystemExit, match="Nothing was spent"):
        debate.set_budget(FakeLLM(), 0.5, 1.2, "a guess", lambda q: "")
    llm = FakeLLM()
    debate.set_budget(llm, 0.5, 1.2, "a guess", lambda q: "y")
    assert llm.limit == 0.5


def test_a_budget_needs_known_prices():
    with pytest.raises(RuntimeError, match="DEBATE_PRICE_INPUT"):
        debate.set_budget(FakeLLM(prices=None), 2, None, None)


@pytest.mark.parametrize("text", ["0", "-1", "nan", "inf", "two"])
def test_bad_amounts(text):
    with pytest.raises(argparse.ArgumentTypeError):
        debate.dollars(text)


def test_expected_cost_uses_past_runs_of_the_same_model(home):
    assert debate.expected_cost(SHEET, FakeLLM(), OPTIONS)[1].startswith("a rough guess")
    for i, (model, cost, verdict) in enumerate([("fake", 1, {"x": 1}), ("fake", 3, {"x": 1}), ("other", 9, {"x": 1}), ("fake", 9, None)]):
        (home / f"runs/r{i}").mkdir(parents=True)
        (home / f"runs/r{i}/debate.json").write_text(json.dumps({"model": model, "cost": cost, "options": OPTIONS, "verdict": verdict}))
    assert debate.expected_cost(SHEET, FakeLLM(), OPTIONS) == (2, "average of your last 2")


class StubClient:
    """Stands in for anthropic.Anthropic and uses as many tokens as it is allowed."""

    def __init__(self, model="claude-opus-5-6", stop="max_tokens"):
        self.sent, self.model, self.stop = [], model, stop
        self.beta = SimpleNamespace(messages=SimpleNamespace(create=self.create))

    def create(self, **args):
        self.sent.append(args)
        usage = SimpleNamespace(input_tokens=len(args["messages"][0]["content"]) // 4, output_tokens=args["max_tokens"],
                                cache_creation_input_tokens=0, cache_read_input_tokens=None)
        return SimpleNamespace(usage=usage, model=self.model, stop_reason=self.stop, content=[SimpleNamespace(type="text", text="Hi")])


@pytest.mark.parametrize("served_by", ["claude-opus-5-6", "an-older-model"])
def test_claude_cannot_spend_more_than_its_allowance(served_by):
    client = StubClient(served_by)
    llm = models.Claude(client)
    llm.limit = 0.15
    with pytest.raises(models.BudgetReached, match="full answer"):
        llm.ask("rules", "x" * 5000, "medium", allowance=llm.share())
    assert client.sent[0]["max_tokens"] < models.MAX_TOKENS
    assert 0 < llm.spent <= llm.limit
    with pytest.raises(models.BudgetReached, match="might not fit"):
        llm.ask("rules", "x" * 5000, "medium", allowance=llm.share())
    assert len(client.sent) == 1


def test_without_a_budget_answers_get_the_full_length():
    client = StubClient(stop="end_turn")
    assert models.Claude(client).ask("rules", "x", "medium") == "Hi"
    assert client.sent[0]["max_tokens"] == models.MAX_TOKENS


def test_prices_for_other_models():
    assert models.custom_prices({}) is None
    assert models.custom_prices({"DEBATE_PRICE_INPUT": "0", "DEBATE_PRICE_OUTPUT": "0"})["output"] == 0
    for bad in ({"DEBATE_PRICE_INPUT": "1"}, {"DEBATE_PRICE_INPUT": "x", "DEBATE_PRICE_OUTPUT": "1"},
                {"DEBATE_PRICE_INPUT": "-1", "DEBATE_PRICE_OUTPUT": "1"}):
        with pytest.raises(RuntimeError):
            models.custom_prices(bad)


def test_ratios_that_mean_nothing_are_left_out():
    rows, missing = factsheet.ratios({"industryKey": "banks-diversified", "grossMargins": 0.0, "freeCashflow": 5, "beta": 1.1})
    assert rows == [("Beta", 1.1, "")]
    assert "Gross margin (does not apply to banks)" in missing and "Market value" in missing
    rows, missing = factsheet.ratios({"industryKey": "biotechnology", "grossMargins": 0.0, "operatingMargins": -0.5})
    assert rows == [("Operating margin", -50.0, "%")] and "Gross margin" in missing


def test_gaps_reach_the_analysts_and_the_readers(monkeypatch):
    sheet = {**SHEET, "missing": ["Gross margin", "news headlines"]}
    assert "Not available on this sheet: Gross margin; news headlines." in factsheet.render(sheet)
    speeches, verdict = debate.debate(sheet, FakeLLM(), say=lambda *_: None)
    assert "**Not available:** Gross margin; news headlines." in debate.transcript({**debate.new_state(sheet, "fake"), "speeches": speeches, "verdict": verdict})


def test_personal_finance_headlines_are_left_out():
    assert not factsheet.about("1,000 Shares of Apple Can Move From an IRA to a Roth Without Being Sold", "AAPL", "Apple Inc.")
    assert factsheet.about("Apple to pay Samsung about 30% more for mobile DRAM", "AAPL", "Apple Inc.")


def test_dropping_facts_keeps_the_other_ids():
    sheet = factsheet.drop(SHEET, ["F2", " f27"])
    assert len(sheet["facts"]) == len(SHEET["facts"]) - 2
    assert {"F1", "F3"} <= {f["id"] for f in sheet["facts"]}
    with pytest.raises(LookupError, match="F99"):
        factsheet.drop(SHEET, ["F99"])


def test_share_classes_written_with_a_dot(monkeypatch):
    import pandas as pd
    import yfinance

    class Ticker:
        def __init__(self, name):
            days = pd.bdate_range("2025-01-01", periods=300)
            self.name = name
            self.closes = pd.Series([] if name == "BRK.B" else [100.0] * 300, index=days[:0 if name == "BRK.B" else 300], dtype=float)
            self.history_metadata, self.info = {"currency": "USD"}, {"longName": "Berkshire", "marketCap": 1.0}

        def history(self, period):
            return pd.DataFrame({"Close": self.closes})

        def get_news(self, count):
            return []

    monkeypatch.setattr(yfinance, "Ticker", Ticker)
    monkeypatch.delenv("SEC_CONTACT", raising=False)
    sheet = factsheet.fetch("brk.b")
    assert sheet["ticker"] == "BRK-B" and "SEC filings and annual accounts" in sheet["missing"]


def test_several_judges_are_averaged_and_their_spread_shown():
    def verdict(p):
        return answer(debate.Verdict, prob_beats_3m=p, prob_beats_6m=p, prob_beats_12m=p, reasoning=f"r{p}").model_dump()
    v = debate.combine([verdict(0.4), verdict(0.55), verdict(0.7)])
    assert v["prob_beats_12m"] == pytest.approx(0.55) and v["reasoning"] == "r0.55" and v["spread"]["12"] == [0.4, 0.7]
    assert "average of 3 judges, who ranged from 40% to 70% over 3 months" in " ".join(debate.forecast_lines(SHEET, v))


def test_judges_and_baseline_are_run_and_logged(home, monkeypatch):
    llm = FakeLLM()
    run(monkeypatch, llm, sheet_file(home), "--judges", "3")
    assert len(llm.calls) == 16 + 3 + 1
    assert "<speech" not in llm.calls[-1].text  # the baseline never sees the debate
    entry = json.loads(debate.LOG.read_text())
    assert entry["judges"] == 3 and entry["forecasts"][2]["prob_sheet_only"] == 0.6
    llm = FakeLLM()
    run(monkeypatch, llm, sheet_file(home), "--no-baseline")
    assert len(llm.calls) == 17


def test_a_budget_that_only_misses_the_baseline_still_finishes(home, monkeypatch):
    llm = FakeLLM()
    run(monkeypatch, llm, sheet_file(home), "--budget", "1.75")
    folder, state = only_run(home)
    assert state["verdict"] and state["baseline"] is None and (folder / "transcript.md").exists()
    assert debate.finished(debate.load_run(folder))
