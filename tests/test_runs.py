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
             "prob_beats_12m": 0.6, "reasoning": "Because.", "would_change_my_mind": "A new CFO.",
             "trigger_happened": "yes", "trigger_note": "One was named.", "low": 60, "high": 120, **changes}
    return schema.model_validate({k: known[k] for k in schema.model_fields})


class FakeLLM(models.Meter):
    """Answers at once, charges a fixed price, and can fail on chosen calls."""

    def __init__(self, fail_on=(), cost=0.1, prices=PRICES, text="Revenue was $4.85B [F6].", **changes):
        super().__init__("fake", prices)
        self.prices_line = "\n\nPrice range, next 12 months: low $70.00, high $110.00"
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
        return answer(schema, **self.changes) if schema else self.text + (self.prices_line if "Price range" in text else "")


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    monkeypatch.setattr(debate, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(debate, "LOG", tmp_path / "verdicts.jsonl")
    monkeypatch.setattr(debate, "RESULTS", tmp_path / "results.jsonl")
    monkeypatch.setattr(debate, "HERE", tmp_path)
    return tmp_path


def run(monkeypatch, llm, *args, budget="none", start=None):
    """Runs the command, with no budget unless the test is about budgets."""
    if budget and "--budget" not in args and llm.prices:
        args = ("--budget", budget, *args)
    monkeypatch.setattr(debate, "connect", lambda: llm)
    monkeypatch.setattr(debate.os, "environ", {})
    monkeypatch.setattr(sys, "argv", ["debate.py", *map(str, args)])
    (start or debate.main)()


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


def test_where_the_budget_comes_from():
    assert debate.choose_budget(None, {}) == (1, "the default")
    assert debate.choose_budget(None, {"DEBATE_BUDGET": "$2.50"}) == (2.5, "from config.ini")
    assert debate.choose_budget(3, {"DEBATE_BUDGET": "2.50"}) == (3, "from --budget")
    with pytest.raises(RuntimeError, match="budget in config.ini: 'lots'"):
        debate.choose_budget(None, {"DEBATE_BUDGET": "lots"})


def test_the_budget_is_shown_and_never_asked_for(monkeypatch, capsys):
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("asked a question"))
    llm = FakeLLM()
    debate.set_budget(llm, 1, "the default", 1.2, "a guess")
    said = capsys.readouterr()
    assert llm.limit == 1 and "about $1.20" in said.out and "Budget: $1.00 (the default)" in said.out and "may not cover it" in said.err
    debate.set_budget(llm, debate.dollars("none"), "from --budget", 1.2, "a guess")
    assert llm.limit is None and "no limit" in capsys.readouterr().out


def test_one_dollar_is_the_limit_when_nothing_is_set(home, monkeypatch):
    with pytest.raises(models.BudgetReached):
        run(monkeypatch, FakeLLM(), sheet_file(home), budget=None)
    assert only_run(home)[1]["cost"] <= 1


def test_the_budget_in_the_config_file_is_used(home, monkeypatch, capsys):
    (home / "config.ini").write_text("[debate]\nbudget = 5\n")
    run(monkeypatch, FakeLLM(), sheet_file(home), budget=None)
    assert only_run(home)[1]["verdict"] and "Budget: $5.00 (from config.ini)" in capsys.readouterr().out


def test_a_model_without_prices(home, monkeypatch, capsys):
    llm = FakeLLM(prices=None)
    with pytest.raises(RuntimeError, match="price_input"):
        debate.set_budget(llm, 2, "from config.ini")
    run(monkeypatch, llm, sheet_file(home), budget=None)  # the default is no reason to refuse
    assert capsys.readouterr().out.count("No budget: prices for fake aren't known") == 1 and only_run(home)[1]["verdict"]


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


def test_a_watchlist_shares_one_budget_and_ranks_what_finished(home, monkeypatch, capsys):
    paths = []
    for name in ("AAA", "BBB", "CCC"):
        paths.append(home / f"{name}.json")
        paths[-1].write_text(json.dumps({**REAL, "ticker": name}))
    with pytest.raises(SystemExit, match="budget"):
        run(monkeypatch, FakeLLM(), *paths, "--budget", "2.5")
    out = capsys.readouterr().out
    assert "| AAA | BEATS the benchmark | 45% | 50% | 60% | $70.00 to $110.00 | under 1 s |" in out
    assert "| BBB | Not finished |  |  |  |  |  | --resume BBB-" in out and "| CCC | Not finished |  |  |  |  |  | not started |" in out
    assert len(list((home / "runs").glob("watchlist-*.md"))) == 1


def test_one_bad_ticker_or_failed_call_does_not_stop_a_watchlist(home, monkeypatch, capsys):
    good = home / "good.json"
    good.write_text(json.dumps({**REAL, "ticker": "GOOD"}))
    run(monkeypatch, FakeLLM(fail_on=[1]), home / "missing.json", sheet_file(home), good)
    out = capsys.readouterr().out
    assert "| GOOD | BEATS" in out and "| ACME | Not finished" in out and "missing.json | Not finished" in out


def test_ranking_puts_the_best_first():
    def state(p):
        return {"seconds": 5, "speeches": [], "verdict": answer(debate.Verdict, prob_beats_12m=p).model_dump()}
    table = debate.ranking([("LOW", state(0.2), ""), ("NONE", None, "x"), ("HIGH", state(0.8), "")])
    assert table.index("HIGH") < table.index("LOW") < table.index("NONE")


def test_an_update_shows_what_changed(home, monkeypatch):
    run(monkeypatch, FakeLLM(prob_beats_12m=0.41), sheet_file(home))
    facts = [{**f} for f in REAL["facts"]]
    facts[0]["value"] = 101.04  # up 20%
    facts[3]["value"] = -6.0  # under two points, so not worth a line
    facts.append({"id": "F28", "label": "Filing 8-K", "value": "filed 2027-02-01: results", "unit": "", "source": "SEC", "as_of": "2027-02-01"})
    llm = FakeLLM()
    run(monkeypatch, llm, sheet_file(home, {**REAL, "as_of": "2027-02-02", "facts": facts}), "--update")
    judge = next(c for c in llm.calls if c.schema is debate.UpdateVerdict)
    assert "A new CFO." in judge.text and "41%" not in judge.text and "0.41" not in judge.text  # the old forecast is kept from the judge
    page = next(p for p in (home / "runs").glob("*/transcript.md") if "What changed" in p.read_text()).read_text()
    assert "What changed since 2026-12-29" in page and "41% to 60% over 12 months" in page
    assert "- Share price: $84.20 to $101.04 (+20%)" in page and "- New: Filing 8-K, filed 2027-02-01: results" in page
    assert "DEMO 3-month total return: -6.80%" not in page and "This has happened. One was named." in page


def test_a_first_update_is_just_a_debate(home, monkeypatch, capsys):
    run(monkeypatch, FakeLLM(), sheet_file(home), "--update")
    assert "this is its first" in capsys.readouterr().out and only_run(home)[1]["previous"] is None


def test_a_follow_up_changes_nothing_but_the_transcript(home, monkeypatch):
    run(monkeypatch, FakeLLM(), sheet_file(home))
    folder, before = only_run(home)
    log = debate.LOG.read_text()
    llm = FakeLLM(text="Debt is $9.9B [F18].")
    run(monkeypatch, llm, "--ask", folder.name, "What does the bear say about debt?")
    _, after = only_run(home)
    assert "You are the BEAR" in llm.calls[0].system[1]["text"]
    assert after["verdict"] == before["verdict"] and after["cost"] == before["cost"] and debate.LOG.read_text() == log
    page = (folder / "transcript.md").read_text()
    assert "Questions afterwards" in page and "$9.9B: not on the sheet" in page
    with pytest.raises(LookupError, match="name who should answer"):
        run(monkeypatch, llm, "--ask", folder.name, "What about debt?")


def test_follow_ups_need_a_finished_debate(home, monkeypatch):
    with pytest.raises(RuntimeError):
        run(monkeypatch, FakeLLM(fail_on=[5]), sheet_file(home))
    with pytest.raises(RuntimeError, match="isn't finished"):
        run(monkeypatch, FakeLLM(), "--ask", only_run(home)[0], "Bull, why?")


@pytest.mark.parametrize("args", [[], ["AAPL", "--score"], ["--score", "--resume", "x"], ["A", "B", "--drop", "F1"], ["A,B", "--drop", "F1"], [","]])
def test_commands_that_make_no_sense(monkeypatch, args):
    with pytest.raises(SystemExit):
        run(monkeypatch, FakeLLM(), *args)


def test_calls_go_one_by_one_when_money_is_short():
    client = StubClient(stop="end_turn")
    llm = models.Claude(client)
    assert llm.at_once(4, 1000, "medium") == 4
    llm.limit = 0.25
    assert llm.at_once(4, 1000, "medium") == 2
    llm.limit = 0.01
    assert llm.at_once(4, 1000, "medium") == 1  # and that one is refused before it is sent
    with pytest.raises(models.BudgetReached):
        debate.debate(SHEET, llm, say=lambda *_: None)
    assert not client.sent


def test_a_pasted_comment_is_ignored(home, monkeypatch):
    run(monkeypatch, FakeLLM(), sheet_file(home), "--budget", "9", "#", "stop", "before", "$9")
    assert only_run(home)[1]["verdict"]


@pytest.mark.parametrize("seconds, words", [(None, None), (0.2, "under 1 s"), (59.4, "59 s"), (59.6, "1 min 0 s"), (272, "4 min 32 s"),
                                            (3599.7, "1 h 0 min"), (3900, "1 h 5 min")])
def test_duration(seconds, words):
    assert debate.duration(seconds) == words


class Clock:
    """Each model call takes ten seconds."""

    def __init__(self, llm):
        self.llm, self.start = llm, 1000

    def monotonic(self):
        return self.start + 10 * len(self.llm.calls)


def test_time_adds_up_over_a_resume_and_reaches_every_output(home, monkeypatch, capsys):
    llm = FakeLLM(fail_on=[9])
    monkeypatch.setattr(debate, "time", Clock(llm))
    with pytest.raises(SystemExit, match="line dropped\nTime taken: 2 min 0 s, without a verdict"):
        run(monkeypatch, llm, sheet_file(home), start=debate.cli)
    folder, state = only_run(home)
    assert state["seconds"] == 120
    llm = FakeLLM()
    clock = Clock(llm)
    clock.start = 99999  # long after: the gap must not count
    monkeypatch.setattr(debate, "time", clock)
    run(monkeypatch, llm, "--resume", folder.name)
    assert only_run(home)[1]["seconds"] == 120 + 70
    assert "Time taken: 3 min 10 s" in capsys.readouterr().out
    for name in ("transcript.md", "transcript.html"):
        assert "Time taken: 3 min 10 s." in (folder / name).read_text()


def test_a_debate_begun_before_times_were_kept(home, monkeypatch, capsys):
    with pytest.raises(RuntimeError):
        run(monkeypatch, FakeLLM(fail_on=[9]), sheet_file(home))
    folder, state = only_run(home)
    del state["seconds"]
    (folder / "debate.json").write_text(json.dumps(state))
    capsys.readouterr()
    run(monkeypatch, FakeLLM(), "--resume", folder.name)
    assert "(this session only: earlier time wasn't recorded)" in capsys.readouterr().out
    assert "Time taken" not in (folder / "transcript.md").read_text()


def test_the_time_is_shown_when_the_judge_fails(home, monkeypatch):
    with pytest.raises(SystemExit, match="line dropped\nTime taken: .*, without a verdict"):
        run(monkeypatch, FakeLLM(fail_on=[17]), sheet_file(home), start=debate.cli)
    folder, state = only_run(home)
    del state["seconds"]  # a debate begun by an older version, continued and failing again
    (folder / "debate.json").write_text(json.dumps(state))
    with pytest.raises(SystemExit, match="Time taken: .*, without a verdict .this session only"):
        run(monkeypatch, FakeLLM(fail_on=[1]), "--resume", folder.name, start=debate.cli)


def test_the_time_is_shown_when_the_data_cannot_be_fetched(home, monkeypatch):
    with pytest.raises(SystemExit, match="missing.json'\nTime taken: "):
        run(monkeypatch, FakeLLM(), home / "missing.json", start=debate.cli)


def test_the_time_is_shown_after_ctrl_c_and_after_a_bug(monkeypatch, capsys):
    def fails_with(error):
        def main():
            raise error
        monkeypatch.setattr(debate, "main", main)
    fails_with(KeyboardInterrupt())
    with pytest.raises(SystemExit, match="Stopped.\nTime taken: "):
        debate.cli()
    fails_with(ZeroDivisionError())
    with pytest.raises(ZeroDivisionError):
        debate.cli()
    assert "Time taken: " in capsys.readouterr().err


@pytest.mark.parametrize("given", [["AAPL,tsla,NVDA"], ["AAPL,", "TSLA,", "NVDA"], ["AAPL", "TSLA", "NVDA,aapl"], [" AAPL ,,TSLA, NVDA "]])
def test_stocks_can_be_separated_by_commas_or_spaces(given):
    assert debate.stock_list(given) == ["AAPL", "TSLA", "NVDA"]


def test_sheet_paths_in_a_list(tmp_path):
    odd = tmp_path / "a,b.json"
    odd.write_text("{}")
    assert debate.stock_list([str(odd), "x/One.json,aapl"]) == [str(odd), "x/One.json", "AAPL"]


def test_a_comma_list_runs_in_order_and_is_ranked(home, monkeypatch, capsys):
    monkeypatch.setattr(factsheet, "fetch", lambda ticker, *_: {**REAL, "ticker": ticker})
    run(monkeypatch, FakeLLM(), "BBB,AAA")
    out = capsys.readouterr().out
    assert out.index("##### BBB #####") < out.index("##### AAA #####") < out.index("# Ranked by")
    assert len(debate.LOG.read_text().splitlines()) == 2
