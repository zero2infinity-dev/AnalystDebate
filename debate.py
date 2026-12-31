"""AI Analyst Debate Club.

  python debate.py AAPL                      fetch data, then debate
  python debate.py AAPL,MSFT,NVDA            debate each in turn, then rank them
  python debate.py AAPL --budget 2           stop before spending more than $2 in all
  python debate.py AAPL --peers MSFT,GOOGL   put these companies on the sheet to compare with
  python debate.py AAPL --update             debate it again and show what changed since last time
  python debate.py AAPL --fetch-only         just save the fact sheet, to read or edit first
  python debate.py sheets/demo.json          debate a saved sheet
  python debate.py --resume RUN              carry on with a debate that stopped
  python debate.py --ask RUN "Bear, what about the debt?"
  python debate.py --score                   check past forecasts against what happened
"""
import argparse
import json
import math
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path
from typing import Literal

import anthropic
import openai
from pydantic import BaseModel, Field

import config
import factsheet
import filings
import page
import prices
import score
from factcheck import Checker
from models import CHARS_PER_TOKEN, BudgetReached, Claude, connect  # noqa: F401
from prompts import BASELINE, FOLLOW_UP, HOUSE_RULES, JUDGE, RANGE, ROLES, ROUNDS, TRIGGER

HERE = Path(__file__).parent
RUNS = HERE / "runs"
LOG = HERE / "verdicts.jsonl"
RESULTS = HERE / "results.jsonl"
MONTHS = (3, 6, 12)
DEFAULT_BUDGET = 1.0  # dollars a run, unless --budget or config.ini says otherwise


class Score(BaseModel):
    evidence: int = Field(ge=1, le=10)
    logic: int = Field(ge=1, le=10)
    accuracy: int = Field(ge=1, le=10)
    comment: str = Field(description="One or two sentences on what decided the scores")


class Verdict(BaseModel):
    bull: Score
    bear: Score
    quant: Score
    skeptic: Score
    prob_beats_3m: float = Field(ge=0, le=1)
    prob_beats_6m: float = Field(ge=0, le=1)
    prob_beats_12m: float = Field(ge=0, le=1)
    reasoning: str = Field(description="What decided the forecast, in under 150 words of plain language")
    would_change_my_mind: str = Field(description="One observable event or number")


class UpdateVerdict(Verdict):
    trigger_happened: Literal["yes", "no", "cannot tell"] = Field(description="Whether the earlier judge's event has happened")
    trigger_note: str = Field(description="One sentence on what in the fact sheet shows this")


class SheetOnly(BaseModel):
    prob_beats_3m: float = Field(ge=0, le=1)
    prob_beats_6m: float = Field(ge=0, le=1)
    prob_beats_12m: float = Field(ge=0, le=1)


def combine(verdicts):
    """Average the judges' forecasts; the words and scores come from the judge nearest that average."""
    average = {f"prob_beats_{m}m": sum(v[f"prob_beats_{m}m"] for v in verdicts) / len(verdicts) for m in MONTHS}
    typical = min(verdicts, key=lambda v: sum(abs(v[k] - p) for k, p in average.items()))
    if len(verdicts) == 1:
        return typical
    spread = {str(m): [min(v[f"prob_beats_{m}m"] for v in verdicts), max(v[f"prob_beats_{m}m"] for v in verdicts)] for m in MONTHS}
    return {**typical, **average, "judges": len(verdicts), "spread": spread}


def call(it):
    """The verdict and confidence come from the 12-month forecast, so they can never disagree with it."""
    p = it["prob_beats_12m"]
    word = "BEATS the benchmark" if p >= 0.55 else "LAGS the benchmark" if p <= 0.45 else "NO EDGE"
    return word, max(p, 1 - p)


def as_text(speeches):
    return "\n\n".join(f"<speech round=\"{s['round']}\" speaker=\"{s['speaker']}\">\n{s['text']}\n"
                       + (f"{prices.line(s['range'])}\n" if s.get("range") else "") + "</speech>" for s in speeches)


def new_state(sheet, model, judges=1, baseline=False):
    options = {"judges": judges, "baseline": baseline, "filings": bool(sheet.get("documents"))}
    return {"model": model, "sheet": sheet, "options": options, "previous": None, "speeches": [], "pending": {},
            "verdicts": [], "verdict": None, "baseline": None, "cost": 0, "seconds": 0, "follow_ups": [], "follow_up_cost": 0}


def finished(state):
    return bool(state["verdict"] and (state["baseline"] or not state["options"]["baseline"]))


def in_batches(llm, jobs, work, chars, effort):
    """Run work(job, allowance) for every job, as many at a time as the budget allows."""
    jobs = list(jobs)
    while jobs:
        n = llm.at_once(len(jobs), chars, effort)
        batch, jobs, allowance = jobs[:n], jobs[n:], llm.share(n)
        with ThreadPoolExecutor(n) as pool:
            calls = [pool.submit(work, job, allowance) for job in batch]
        for c in calls:
            c.result()  # raises if that call failed; the others are already saved


def debate(sheet, llm, say=print, state=None, save=lambda: None):
    """Fills in `state`, calling `save` after every answer, and skips whatever `state` already holds."""
    state = state or new_state(sheet, llm.model)
    if sheet.get("documents"):
        say("\n=== Reading the filings ===")
        try:
            sheet = filings.add_quotes(sheet, llm)
        except BudgetReached:
            raise
        except RuntimeError as e:  # no usable answer: the debate can go on without quotes
            say(f"No quotes: {e}")
            sheet = {k: v for k, v in sheet.items() if k != "documents"}
            sheet["missing"] = [*sheet.get("missing", []), "quotes from the filings"]
        state["sheet"] = sheet
        for f in sheet["facts"]:
            if f["label"].startswith("Quote on "):
                say(f"[{f['id']}] {f['label']}: {f['value']} ({f['source']}, {f['as_of']})")
        save()
    speeches, pending = state["speeches"], state["pending"]
    shared = f"{HOUSE_RULES}\n\n<fact_sheet>\n{factsheet.render(sheet)}\n</fact_sheet>"
    checker, lock = Checker(sheet["facts"]), threading.Lock()
    for s in speeches:
        checker.check(s["text"])  # so sums that were checked before a pause can still be quoted

    for name, task in ROUNDS[len(speeches) // len(ROLES):]:
        say(f"\n=== {name} ===")
        so_far = f"The debate so far:\n\n{as_text(speeches)}\n\n" if speeches else ""
        todo = [role for role in ROLES if role not in pending]

        def speak(role, allowance):
            system = [{"type": "text", "text": shared, "cache_control": {"type": "ephemeral"}},
                      {"type": "text", "text": ROLES[role]}]
            text = llm.ask(system, f"{so_far}{name}. {task}", "medium", allowance=allowance)
            with lock:
                pending[role] = text
                save()

        # Each sees only earlier rounds, so nobody gains from going last.
        in_batches(llm, todo, speak, len(shared) + len(so_far) + 1000, "medium")
        for role in ROLES:
            text, given = prices.take(pending[role], sheet["price"]) if name == ROUNDS[-1][0] else (pending[role], None)
            flags = checker.check(text)
            speeches.append({"round": name, "speaker": role, "text": text, "flags": flags, **({"range": given} if given else {})})
            say(f"\n{role.upper()}: {text}" + (f"\n\n{prices.line(given)}" if given else ""))
            for f in flags:
                say(f"   ! {f['kind']} {f['detail']}")
        pending.clear()
        save()

    fact_sheet = f"<fact_sheet>\n{factsheet.render(sheet)}\n</fact_sheet>"
    # A closing statement without a "range" entry hasn't been asked yet; None means that asking didn't work.
    silent = [s for s in speeches if s["round"] == ROUNDS[-1][0] and "range" not in s] if not state["verdict"] else []
    if silent:
        say("\n=== Price ranges left out of the closing statements ===")
        said = as_text(speeches)

        def name_prices(s, allowance):
            system = [{"type": "text", "text": shared, "cache_control": {"type": "ephemeral"}}, {"type": "text", "text": ROLES[s["speaker"]]}]
            try:
                given = llm.ask(system, f"The debate:\n\n{said}\n\n{RANGE.format(price=sheet['price'])}", "medium", prices.PriceRange, allowance).model_dump()
            except BudgetReached:
                raise
            except RuntimeError:  # no usable answer: the debate can go on without it
                given = None
            with lock:
                s["range"] = given if given and prices.sensible(**given, price=sheet["price"]) else None
                save()

        in_batches(llm, silent, name_prices, len(shared) + len(said) + 2000, "medium")
        for s in silent:
            say(f"{s['speaker']}: {prices.line(s['range']) if s['range'] else 'gave no usable prices'}")

    if not state["verdict"]:
        say("\n=== Judge ===")
        flags = [f"- {s['speaker']}, {s['round']}: {f['kind']} {f['detail']}" for s in speeches for f in s["flags"]]
        todo = state["options"]["judges"] - len(state["verdicts"])
        previous = state["previous"]
        # The judge is told what to look for, but not the earlier forecast, which could pull this one towards it.
        trigger = "\n\n" + TRIGGER.format(**previous) if previous else ""

        def judge(_, allowance):
            verdict = llm.ask(
                JUDGE,
                f"{fact_sheet}\n\n{as_text(speeches)}\n\n"
                f"<fact_check_flags>\n{chr(10).join(flags) or 'None'}\n</fact_check_flags>\n\nScore the speakers and give your forecast.{trigger}",
                "high", UpdateVerdict if previous else Verdict, allowance)
            with lock:
                state["verdicts"].append(verdict.model_dump())
                save()

        in_batches(llm, range(todo), judge, len(JUDGE) + len(fact_sheet) + len(as_text(speeches)) + 5000, "high")
        state["verdict"] = combine(state["verdicts"])
        save()

    if not finished(state):
        say("\n=== The same forecast from the fact sheet alone ===")
        try:
            state["baseline"] = llm.ask(BASELINE, f"{fact_sheet}\n\nGive your forecast.", "high", SheetOnly, llm.share()).model_dump()
            say(", ".join(f"{state['baseline'][f'prob_beats_{m}m']:.0%} over {m} months" for m in MONTHS))
        except BudgetReached:  # nice to have, so not a reason to hold back a finished debate
            state["options"]["baseline"] = False
            say("Skipped: the budget is used up.")
        save()
    return speeches, state["verdict"]


def scores_table(v):
    rows = ["| Speaker | Evidence | Logic | Accuracy | Total /30 | Why |", "|---|---|---|---|---|---|"]
    for role in sorted(ROLES, key=lambda r: -sum(v[r.lower()][k] for k in ("evidence", "logic", "accuracy"))):
        s = v[role.lower()]
        comment = s["comment"].replace("|", "/").replace("\n", " ")
        rows.append(f"| {role} | {s['evidence']} | {s['logic']} | {s['accuracy']} | "
                    f"{s['evidence'] + s['logic'] + s['accuracy']} | {comment} |")
    return "\n".join(rows)


def range_table(state):
    """Markdown for the analysts' price ranges, or nothing."""
    rows = prices.rows(state)
    return "\n".join(f"| {' | '.join(r)} |" for r in (prices.HEADS, ("---",) * 3, *rows)) if rows else ""


def forecast_lines(sheet, v, baseline=None):
    """The probabilities in words, with how far the judges disagreed and what the sheet alone gave."""
    def listed(p):
        return ", ".join(f"{p[f'prob_beats_{m}m']:.0%} over {m} months" for m in MONTHS)
    out = [f"Chance of beating {sheet['benchmark']['ticker']}: {listed(v)}."]
    if v.get("spread"):
        ranges = ", ".join(f"{low:.0%} to {high:.0%} over {m} months" for m, (low, high) in v["spread"].items())
        out.append(f"That is the average of {v['judges']} judges, who ranged from {ranges}.")
    if baseline:
        out.append(f"From the fact sheet alone, without the debate: {listed(baseline)}.")
    return out


def duration(seconds):
    """Time in words, or None if it wasn't recorded."""
    if seconds is None:
        return None
    whole = round(seconds)
    if whole < 60:
        return f"{whole} s" if whole else "under 1 s"
    if whole < 3600:
        return f"{whole // 60} min {whole % 60} s"
    minutes = round(seconds / 60)
    return f"{minutes // 60} h {minutes % 60} min"


def flag_lines(flags):
    return "\n".join(f"> Fact check: {f['kind'].replace('_', ' ').lower()}. {f['detail']}" for f in flags)


def changes(old, new):
    """What moved between two sheets on the same stock, in words."""
    before, out = {f["label"]: f for f in old["facts"]}, []
    for f in new["facts"]:
        was, now, unit = before.get(f["label"], {}).get("value"), f["value"], f["unit"]
        if isinstance(now, (int, float)) and isinstance(was, (int, float)):
            points = now - was
            if unit == "%" and abs(points) >= 2:
                note = f"{points:+.1f} points"
            elif unit != "%" and was and abs(points / was) >= 0.05:
                note = f"{points / abs(was):+.0%}"
            else:
                continue
            out.append(f"{f['label']}: {factsheet.show(was, unit)} to {factsheet.show(now, unit)} ({note})")
        elif f["label"] == "Next results due" and was not in (None, now):
            out.append(f"{f['label']}: {was} to {now}")
    known = {(f["label"], f["value"]) for f in old["facts"]}
    out += [f"New: {f['label']}, {f['value']}" for f in new["facts"]
            if f["label"].startswith("Filing ") and (f["label"], f["value"]) not in known]
    return out


def last_run(ticker):
    """The newest finished debate on this stock, as (folder, state), or None."""
    found = []
    for path in RUNS.glob("*/debate.json"):
        try:
            state = load_run(path.parent)
        except (OSError, ValueError, KeyError):
            continue
        if state["verdict"] and state["sheet"]["ticker"] == ticker:
            found.append((state["sheet"]["as_of"], path.stat().st_mtime, path.parent, state))
    return max(found, key=lambda f: f[:2])[2:] if found else None


def previous_run(sheet):
    """What an update needs from the last debate on this stock, or None if there wasn't one."""
    found = last_run(sheet["ticker"])
    if not found:
        return None
    folder, state = found
    v = state["verdict"]
    return {"run": folder.name, "as_of": state["sheet"]["as_of"], "trigger": v["would_change_my_mind"],
            "forecast": {k: v[k] for k in SheetOnly.model_fields}, "changes": changes(state["sheet"], sheet)}


def update_lines(state):
    """Markdown for the "what changed" section, or nothing."""
    previous, v = state["previous"], state["verdict"]
    if not previous:
        return []
    then = ", ".join(f"{previous['forecast'][f'prob_beats_{m}m']:.0%} to {v[f'prob_beats_{m}m']:.0%} over {m} months" for m in MONTHS)
    answer = {"yes": "This has happened.", "no": "This has not happened."}.get(v["trigger_happened"], "The fact sheet does not settle this.")
    return [f"## What changed since {previous['as_of']}", f"The chance of beating {state['sheet']['benchmark']['ticker']} went from {then}.",
            f"**Last time, this would have changed the judge's mind:** {previous['trigger']}\n\n**Now:** {answer} {v['trigger_note']}",
            "\n".join(f"- {c}" for c in previous["changes"]) or "No figure on the sheet moved much."]


def transcript(state):
    sheet, speeches, v = state["sheet"], state["speeches"], state["verdict"]
    word, confidence = call(v)
    out = [f"# {sheet['name']} ({sheet['ticker']}): the debate",
           f"*Data as of {sheet['as_of']}. The four analysts and the judge are AI agents. This is not investment advice.*"]
    if state["seconds"] is not None:
        out.append(f"Time taken: {duration(state['seconds'])}.")
    if sheet["fictional"]:
        out.append("**Demo: this company and all its figures are invented.**")
    out += [f"## Verdict: {word}, {confidence:.0%} confidence",
            *forecast_lines(sheet, v, state["baseline"]),
            v["reasoning"], f"**What would change the judge's mind:** {v['would_change_my_mind']}", 
            *([f"## Price ranges\n\n{prices.intro(state)}", range_table(state)] if prices.ranges(state) else []),
            "## Scores", scores_table(v), *update_lines(state)]
    current = None
    for s in speeches:
        if s["round"] != current:
            current = s["round"]
            out.append(f"## {current}")
        out.append(f"### {s['speaker']}\n\n{s['text']}")
        if s.get("range"):
            out.append(f"**{prices.line(s['range'])}**")
        if s["flags"]:
            out.append(flag_lines(s["flags"]))
    if state["follow_ups"]:
        out.append("## Questions afterwards\n\nAsked after the verdict, so none of this affected the forecast.")
        for q in state["follow_ups"]:
            out.append(f"**Question:** {q['question']}\n\n### {q['speaker']}\n\n{q['text']}")
            if q["flags"]:
                out.append(flag_lines(q["flags"]))
    out.append("## Fact sheet\n\n" + "\n".join(
        f"- **{f['id']}** {f['label']}: {factsheet.show(f['value'], f['unit'])} "
        + (f"([{f['source']}]({f['url']}), {f['as_of']})" if f.get("url") else f"({f['source']}, {f['as_of']})") for f in sheet["facts"]))
    if sheet.get("missing"):
        out.append("**Not available:** " + "; ".join(sheet["missing"]) + ".")
    return "\n\n".join(out) + "\n"


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    for day in range(d.day, 0, -1):  # 30 Nov + 3 months -> 28 Feb
        try:
            return date(d.year + y, m + 1, day)
        except ValueError:
            pass


def log_verdict(state, folder):
    sheet, v, baseline = state["sheet"], state["verdict"], state["baseline"] or {}
    start = date.fromisoformat(sheet["as_of"])
    word, confidence = call(v)
    entry = {"ticker": sheet["ticker"], "benchmark": sheet["benchmark"]["ticker"], "start": sheet["as_of"],
             "price": sheet["price"], "benchmark_price": sheet["benchmark"]["price"], "verdict": word, "confidence": confidence,
             "forecasts": [{"check_on": add_months(start, m).isoformat(), "months": m, "prob_beats": v[f"prob_beats_{m}m"],
                            "prob_sheet_only": baseline.get(f"prob_beats_{m}m")}
                           for m in MONTHS],
             "model": state["model"], "judges": v.get("judges", 1), "run": folder.name}
    with LOG.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def rough_cost(sheet, llm, options):
    """A guess for the first debate, before there are real costs to go on: 1,500 tokens a speech, 4,000 for the judge."""
    p = llm.prices
    fixed, speech = (len(HOUSE_RULES) + len(factsheet.render(sheet))) / CHARS_PER_TOKEN, 600
    total, n = 0, len(ROLES)
    for i in range(len(ROUNDS)):
        total += n * (fixed * p["cache_read" if i else "cache_write"] + i * n * speech * p["input"] + 1500 * p["output"])
    total += options["judges"] * ((fixed + len(ROUNDS) * n * speech) * p["input"] + 4000 * p["output"])
    total += options["baseline"] * (fixed * p["input"] + 4000 * p["output"])
    text = sum(len(p) for d in sheet.get("documents", []) for p in d["paragraphs"])
    if text:
        total += text / CHARS_PER_TOKEN * p["input"] + 2500 * p["output"]
    return total / 1e6


def expected_cost(sheet, llm, options):
    """The average of the last ten finished debates with this model and these options, or a rough guess. Returns (dollars, where it came from)."""
    past = []
    for path in sorted(RUNS.glob("*/debate.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            run = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if run.get("model") == llm.model and run.get("options") == options and run.get("verdict") and run.get("cost"):
            past.append(run["cost"])
        if len(past) == 10:
            break
    if past:
        return sum(past) / len(past), f"average of your last {len(past)}"
    return rough_cost(sheet, llm, options), "a rough guess until you have run one"


def dollars(text):
    """An amount, or infinity for "none"."""
    if text.strip().lower() == "none":
        return math.inf
    try:
        value = float(text.strip().lstrip("$"))
    except ValueError:
        value = 0
    if not (value > 0 and math.isfinite(value)):
        raise argparse.ArgumentTypeError(f"{text!r} is not an amount in dollars, such as 2 or 1.50, or none for no limit")
    return value


def choose_budget(given, env):
    """--budget, else the one in config.ini, else the default. Returns (dollars, where it came from)."""
    if given:
        return given, "from --budget"
    if env.get("DEBATE_BUDGET"):
        try:
            return dollars(env["DEBATE_BUDGET"]), "from config.ini"
        except argparse.ArgumentTypeError as e:
            raise RuntimeError(f"budget in config.ini: {e}") from None
    return DEFAULT_BUDGET, "the default"


def set_budget(llm, budget, origin, expected=None, source=None):
    """Set the most this run may spend, and say so."""
    if not llm.prices:
        if origin != "the default" and budget != math.inf:
            raise RuntimeError(f"No prices known for {llm.model}, so a budget can't be kept. "
                               "Set price_input and price_output in config.ini (or DEBATE_PRICE_INPUT and DEBATE_PRICE_OUTPUT), "
                               "in dollars per million tokens. Use 0 if it's free, or a budget of none for no limit.")
        print(f"No budget: prices for {llm.model} aren't known. Set price_input and price_output in config.ini to have one.")
        return
    if expected is not None:
        print(f"Expected cost: about ${expected:.2f} ({source})")
    if budget == math.inf:
        llm.limit = None
        print(f"Budget: no limit ({origin})")
        return
    llm.limit = llm.spent + budget
    print(f"Budget: ${budget:.2f} ({origin})")
    if expected is not None and budget < expected:
        print("warning: that may not cover it. If it runs out, what is finished is saved and you can resume.", file=sys.stderr)


def load_sheet(stock, peers="", read_filings=True):
    if stock.endswith(".json"):
        if peers:
            raise LookupError("--peers needs a ticker: a saved sheet is used as it is")
        sheet = json.loads(Path(stock).read_text())
        return sheet if read_filings else {k: v for k, v in sheet.items() if k != "documents"}
    sheet = factsheet.fetch(stock, peers, read_filings)
    path = HERE / "sheets" / f"{sheet['ticker']}-{sheet['as_of']}.json"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(sheet, indent=1))
    print(f"Fact sheet: {path}")
    return sheet


def find_run(name):
    for folder in (Path(name), RUNS / name):
        if (folder / "debate.json").is_file():
            return folder
    raise LookupError(f"no saved debate at {name}")


def load_run(folder):
    old = json.loads((folder / "debate.json").read_text())
    state = {**new_state(old["sheet"], old["model"]), **old}
    if "seconds" not in old and (state["speeches"] or state["pending"]):
        state["seconds"] = None  # begun before times were kept, so a total would be too low
    return state


def save_run(folder, state):
    """Write beside the file and swap, so stopping half way never spoils what was saved."""
    temp = folder / "debate.json.tmp"
    temp.write_text(json.dumps(state, indent=1))
    temp.replace(folder / "debate.json")


def new_folder(ticker):
    name = f"{ticker}-{datetime.now():%Y%m%d-%H%M%S}"
    for suffix in ("", *(f"-{i}" for i in range(2, 100))):  # two debates can start in the same second
        folder = RUNS / (name + suffix)
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            pass
    raise RuntimeError(f"could not make a folder for {name}")


def logged(folder):
    return LOG.exists() and any(json.loads(line)["run"] == folder.name for line in LOG.read_text().splitlines() if line.strip())


def publish(folder, state):
    (folder / "transcript.md").write_text(transcript(state))
    (folder / "transcript.html").write_text(page.render(state, call(state["verdict"])[0], MONTHS, ROLES, duration(state["seconds"])), encoding="utf-8")


def time_note(state, started):
    ending = "" if state["verdict"] else ", without a verdict"
    if state["seconds"] is not None:
        return f"Time taken: {duration(state['seconds'])}{ending}"
    return f"Time taken: {duration(time.monotonic() - started)}{ending} (this session only: earlier time wasn't recorded)"


def run_debate(folder, state, llm):
    """Run or finish one debate, then write its transcript and log its forecast."""
    before, spent = state["cost"], llm.spent
    # Time spent running, added up over every --resume. The gaps between them don't count.
    earlier, started = None if finished(state) else state["seconds"], time.monotonic()

    def save():
        if earlier is not None:
            state["seconds"] = round(earlier + time.monotonic() - started, 1)
        state["cost"] = None if llm.cost() is None or before is None else before + llm.spent - spent
        save_run(folder, state)

    save()
    try:
        debate(state["sheet"], llm, state=state, save=save)
    except (Exception, KeyboardInterrupt) as e:
        save()
        e.time_note = time_note(state, started)  # shown last, under the reason it stopped
        print(f"\nWhat was finished is saved. To carry on: python debate.py --resume {folder.name}", file=sys.stderr)
        raise
    sheet, verdict = state["sheet"], state["verdict"]
    publish(folder, state)
    if not sheet["fictional"] and not logged(folder):
        log_verdict(state, folder)

    word, confidence = call(verdict)
    print(f"\nVERDICT: {word}, {confidence:.0%} confidence\n"
          f"{' '.join(forecast_lines(sheet, verdict, state['baseline']))}\n\n{verdict['reasoning']}\n\n{scores_table(verdict)}")
    if prices.ranges(state):
        print(f"\n{prices.intro(state)}\n\n{range_table(state)}")
    if state["previous"]:
        print("\n" + "\n\n".join(update_lines(state)))
    print(f"\nWeb page: {folder / 'transcript.html'}\nTranscript: {folder / 'transcript.md'}")
    print(time_note(state, started))
    print(f"API cost: about ${state['cost']:.2f}" if state["cost"] is not None
          else f"API cost: see your provider's dashboard ({state['model']})")


def ranking(rows):
    """rows: (ticker, state or None, note). Best forecast first, unfinished ones last."""
    rows = sorted(rows, key=lambda r: -r[1]["verdict"]["prob_beats_12m"] if r[1] else 1)
    return score.table(["Stock", "Verdict", *(f"{m} months" for m in MONTHS), "Average price range", "Time", "Transcript"], [
        (ticker, call(state["verdict"])[0], *(f"{state['verdict'][f'prob_beats_{m}m']:.0%}" for m in MONTHS),
         "${low:,.2f} to ${high:,.2f}".format(**prices.average(state)) if prices.ranges(state) else "", duration(state["seconds"]) or "", note) if state
        else (ticker, "Not finished", *("" for _ in MONTHS), "", "", note) for ticker, state, note in rows])


def run_all(states, failed, llm, fetching=0):
    """Debate each stock in turn. One that fails doesn't stop the others, unless the reason would stop them too."""
    rows, stop, started = [(ticker, None, why) for ticker, why in failed], None, time.monotonic()
    for state in states:
        ticker = state["sheet"]["ticker"]
        if stop:
            rows.append((ticker, None, "not started"))
            continue
        folder = new_folder(ticker)
        print(f"\n\n##### {ticker} #####")
        try:
            run_debate(folder, state, llm)
            rows.append((ticker, state, f"{folder.name}/transcript.html"))
        except (Exception, KeyboardInterrupt) as e:
            why = "stopped" if isinstance(e, KeyboardInterrupt) else explain(e)
            if why is None:
                raise
            print(f"{ticker}: {why}\n{getattr(e, 'time_note', '')}".rstrip(), file=sys.stderr)
            rows.append((ticker, None, f"--resume {folder.name}"))
            if not isinstance(e, RuntimeError) or isinstance(e, BudgetReached):
                stop = why
    table = (f"# Ranked by the chance of beating {states[0]['sheet']['benchmark']['ticker']} over 12 months\n\n{ranking(rows)}\n\n"
            f"Time taken for the list: {duration(fetching + time.monotonic() - started)}. "
            "The forecasts are by AI agents. This is not investment advice.\n")
    path = RUNS / f"watchlist-{datetime.now():%Y%m%d-%H%M%S}.md"
    path.write_text(table)
    print(f"\n\n{table}\nSaved: {path}")
    if llm.cost() is not None:
        print(f"API cost in all: about ${llm.cost():.2f}")
    if stop:
        sys.exit(stop)


def follow_up(folder, question, llm):
    """Put a question to one analyst. Kept apart from the debate, so the verdict and the log never change."""
    state = load_run(folder)
    if not state["verdict"]:
        raise RuntimeError(f"That debate isn't finished. First: python debate.py --resume {folder.name}")
    named = re.search(rf"\b({'|'.join(ROLES)})\b", question, re.I)
    if not named:
        raise LookupError(f"name who should answer: {', '.join(ROLES)}. For example: \"Bear, what about the debt?\"")
    role, sheet, spent, started = named[1].capitalize(), state["sheet"], llm.spent, time.monotonic()
    checker = Checker(sheet["facts"])
    for s in state["speeches"] + state["follow_ups"]:
        checker.check(s["text"])
    earlier = "".join(f"\n\n<question>{q['question']}</question>\n<answer speaker=\"{q['speaker']}\">\n{q['text']}\n</answer>"
                      for q in state["follow_ups"])
    text = llm.ask([{"type": "text", "text": f"{HOUSE_RULES}\n\n<fact_sheet>\n{factsheet.render(sheet)}\n</fact_sheet>"},
                    {"type": "text", "text": ROLES[role]}],
                   f"The debate:\n\n{as_text(state['speeches'])}{earlier}\n\n{FOLLOW_UP}\n\n<question>{question}</question>",
                   "medium", allowance=llm.share())
    flags = checker.check(text)
    state["follow_ups"].append({"question": question, "speaker": role, "text": text, "flags": flags, "model": llm.model,
                                "seconds": round(time.monotonic() - started, 1)})
    state["follow_up_cost"] += llm.spent - spent
    save_run(folder, state)
    publish(folder, state)
    print(f"\n{role.upper()}: {text}")
    if flags:
        print(flag_lines(flags))
    print(f"\nAdded to {folder / 'transcript.html'}\nTime taken: {duration(state['follow_ups'][-1]['seconds'])}" + (f"\nAPI cost: about ${llm.cost():.2f}" if llm.cost() is not None else ""))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stocks", nargs="*", metavar="STOCK", help="US tickers, or paths of saved fact sheets (.json), separated by commas or spaces")
    todo = ap.add_argument_group("other things to do")
    todo.add_argument("--resume", metavar="RUN", help="finish a debate that stopped; RUN is its folder in runs/")
    todo.add_argument("--ask", nargs=2, metavar=("RUN", "QUESTION"), help="ask one analyst about a finished debate; name them in the question")
    todo.add_argument("--score", action="store_true", help="check past forecasts against what happened; costs nothing")
    money = ap.add_argument_group("cost")
    money.add_argument("--budget", type=dollars, metavar="DOLLARS", 
                       help=f"the most to spend in all, or none for no limit (default: budget in config.ini, or {DEFAULT_BUDGET:g})")
    money.add_argument("--judges", type=int, choices=range(1, 6), default=1, metavar="N",
                       help="ask 1 to 5 judges and average their forecasts, to see how settled the verdict is")
    money.add_argument("--no-baseline", action="store_true", help="skip the extra forecast made without the debate")
    money.add_argument("--no-filings", action="store_true", help="skip quotes from the latest filings, which take one more model call")
    facts = ap.add_argument_group("the fact sheet")
    facts.add_argument("--fetch-only", action="store_true", help="save the fact sheet and stop")
    facts.add_argument("--peers", metavar="MSFT,GOOGL", default="", help=f"up to {factsheet.MAX_PEERS} companies to compare with")
    facts.add_argument("--drop", metavar="F27,F31", default="", help="leave these facts off the sheet")
    facts.add_argument("--update", action="store_true", help="show what changed since the last debate on this stock")
    # A Mac's terminal passes a pasted "# comment" on as arguments, so stop reading at the #.
    args = sys.argv[1:]
    a = ap.parse_args(args[:args.index("#")] if "#" in args else args)
    a.stocks = stock_list(a.stocks)
    if bool(a.stocks) + bool(a.resume) + bool(a.ask) + a.score != 1:
        ap.error("give one of: stocks, --resume, --ask or --score")
    if a.drop and len(a.stocks) != 1:
        ap.error("--drop works on one stock at a time, because fact IDs differ between sheets")
    config.apply(HERE / "config.ini", os.environ)
    budget = choose_budget(a.budget, os.environ)

    if a.score:
        record = score.report(*score.score(score.read(LOG), RESULTS))
        (HERE / "track-record.md").write_text(record)
        print(record)
    elif a.ask:
        folder, llm = find_run(a.ask[0]), connect()
        set_budget(llm, *budget)
        follow_up(folder, a.ask[1].strip(), llm)
    elif a.resume:
        folder = find_run(a.resume)
        state = load_run(folder)
        llm = connect()
        if not finished(state):
            if llm.model != state["model"]:
                raise RuntimeError(f"This debate was started with {state['model']}, not {llm.model}. "
                                   "Change the model settings back to finish it.")
            set_budget(llm, *budget)
        run_debate(folder, state, llm)
    else:
        debate_stocks(a, budget)


def stock_list(given):
    """Tickers and sheet paths, separated by commas, spaces or both, without repeats."""
    parts = []
    for text in given:
        parts += [text] if Path(text).is_file() else text.split(",")  # a file's name can have a comma in it
    parts = [p.strip() for p in parts if p.strip()]
    return list(dict.fromkeys(p if p.endswith(".json") else p.upper() for p in parts))


def debate_stocks(a, budget):
    llm = None if a.fetch_only else connect()  # before fetching, so bad settings fail at once
    if llm and not llm.prices:
        set_budget(llm, *budget)  # so that a budget that can't be kept fails at once too
    stocks = a.stocks
    states, failed, fetching = [], [], 0.0
    for stock in stocks:
        started = time.monotonic()
        try:
            sheet = load_sheet(stock, a.peers, not a.no_filings)
            if a.drop:
                sheet = factsheet.drop(sheet, a.drop.split(","))
        except Exception as e:
            why = explain(e)
            if why is None or len(stocks) == 1:
                raise
            print(f"{stock}: {why}", file=sys.stderr)
            failed.append((stock, why))
            fetching += time.monotonic() - started
            continue
        if a.fetch_only:
            print(factsheet.render(sheet))
            if sheet.get("documents"):
                print("Quotes will be picked from: " + ", ".join(f"{d['form']} filed {d['filed']}" for d in sheet["documents"]))
            continue
        state = new_state(sheet, llm.model, a.judges, not a.no_baseline)
        state["seconds"] = round(time.monotonic() - started, 1)  # fetching counts too
        fetching += state["seconds"]
        if a.update:
            state["previous"] = previous_run(sheet)
            if not state["previous"]:
                print(f"No finished debate on {sheet['ticker']} to compare with, so this is its first.")
        states.append(state)
    if a.fetch_only:
        return
    if not states:
        raise LookupError("none of these stocks could be looked up")

    if llm.prices:
        costs = [expected_cost(state["sheet"], llm, state["options"]) for state in states]
        expected = sum(cost for cost, _ in costs)
        source = costs[0][1] if len(states) == 1 else f"for {len(states)} debates"
        set_budget(llm, *budget, expected, source)
    if len(stocks) == 1:
        run_debate(new_folder(states[0]["sheet"]["ticker"]), states[0], llm)
    else:
        run_all(states, failed, llm, fetching)


def explain(e):
    """One line for an error the user can do something about, or None for a bug."""
    if isinstance(e, anthropic.AuthenticationError):
        return "Claude rejected the credentials. Check the key in config.ini, or ANTHROPIC_API_KEY."
    if isinstance(e, anthropic.RateLimitError):
        return "Rate limited, even after retries. Try again in a few minutes."
    if isinstance(e, anthropic.APIStatusError):
        return f"Claude API error {e.status_code}: {e.message}"
    if isinstance(e, anthropic.APIConnectionError):
        return f"Could not reach the Claude API: {e}"
    if isinstance(e, openai.AuthenticationError):
        return "The provider rejected the key. Check the key and provider in config.ini, or DEBATE_API_KEY and DEBATE_BASE_URL."
    if isinstance(e, openai.RateLimitError):
        return f"The provider refused more requests (rate limit or no credit): {e.message}"
    if isinstance(e, openai.APIStatusError):
        return f"Provider error {e.status_code}: {e.message}"
    if isinstance(e, openai.APIConnectionError):
        return f"Could not reach the provider. Check its address in config.ini or DEBATE_BASE_URL: {e}"
    if isinstance(e, TypeError) and "authentication method" in str(e):
        return "No Claude key found. Add one to config.ini. See 'Set up' in README.md."
    if isinstance(e, (LookupError, RuntimeError, OSError)):
        return str(e)
    return None


def cli():
    """main(), with errors explained and the time taken shown however it ends."""
    started = time.monotonic()
    try:
        main()
    except (Exception, KeyboardInterrupt) as e:
        message = "Stopped." if isinstance(e, KeyboardInterrupt) else explain(e)
        took = getattr(e, "time_note", None) or f"Time taken: {duration(time.monotonic() - started)}"
        if message is None:
            print(took, file=sys.stderr)
            raise
        sys.exit(f"{message}\n{took}")


if __name__ == "__main__":
    cli()
