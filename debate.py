"""AI Analyst Debate Club.

  python debate.py AAPL                 fetch data, then debate
  python debate.py AAPL --fetch-only    just save the fact sheet, to read or edit first
  python debate.py sheets/demo.json     debate a saved sheet
"""
import argparse
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

import anthropic
import openai
from pydantic import BaseModel, Field, ValidationError

import factsheet
from factcheck import Checker
from prompts import HOUSE_RULES, JUDGE, ROLES, ROUNDS

DEFAULT_MODEL = "claude-opus-5-6"
PRICES = {"input": 4.00, "cache_write": 5.00, "cache_read": 0.20, "output": 20.00}  # $ per million tokens for DEFAULT_MODEL
HERE = Path(__file__).parent
LOG = HERE / "verdicts.jsonl"
MONTHS = (3, 6, 12)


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


def call(it):
    """The verdict and confidence come from the 12-month forecast, so they can never disagree with it."""
    p = it["prob_beats_12m"]
    word = "BEATS the benchmark" if p >= 0.55 else "LAGS the benchmark" if p <= 0.45 else "NO EDGE"
    return word, max(p, 1 - p)


class Claude:
    def __init__(self, client=None, model=DEFAULT_MODEL):
        self.client = client or anthropic.Anthropic()
        self.model = model
        self.usage = []

    def ask(self, system, text, effort, schema=None):
        args = dict(model=self.model, max_tokens=16000, system=system, messages=[{"role": "user", "content": text}],
                    output_config={"effort": effort},
                    # If a safety filter declines a call, the API retries it on another model.
                    betas=["server-side-fallback-2026-07-01"], fallbacks="default")
        for attempt in (1, 2):
            try:
                if schema:
                    r = self.client.beta.messages.parse(**args, output_format=schema)
                else:
                    r = self.client.beta.messages.create(**args)
            except ValidationError:
                if attempt == 2:
                    raise
                continue
            self.usage.append(r.usage)
            if r.stop_reason == "schema_enforcement_failed" and attempt == 1:
                continue
            break
        out = r.parsed_output if schema else "".join(b.text for b in r.content if b.type == "text").strip()
        if r.stop_reason != "end_turn" or not out:
            raise RuntimeError(f"Claude stopped without a usable answer ({r.stop_reason})")
        return out

    def cost(self):
        """Dollars, or None when we have no prices for the model."""
        if self.model != DEFAULT_MODEL:
            return None

        def total(field):
            return sum(getattr(u, field) or 0 for u in self.usage)
        return (total("input_tokens") * PRICES["input"] + total("cache_creation_input_tokens") * PRICES["cache_write"]
                + total("cache_read_input_tokens") * PRICES["cache_read"] + total("output_tokens") * PRICES["output"]) / 1e6


class OpenAICompatible:
    """Any provider with an OpenAI-style chat completions endpoint."""

    def __init__(self, base_url, model, key):
        self.client = openai.OpenAI(base_url=base_url, api_key=key)
        self.model = model

    def ask(self, system, text, effort, schema=None):
        # Effort, output limits and enforced schemas differ between providers, so none are sent.
        # The schema goes in the prompt and pydantic checks the answer.
        if not isinstance(system, str):
            system = "\n\n".join(block["text"] for block in system)
        if schema:
            text += ("\n\nReply with one JSON object and nothing else, matching this JSON schema:\n"
                     + json.dumps(schema.model_json_schema()))
        for attempt in (1, 2):
            r = self.client.chat.completions.create(
                model=self.model, messages=[{"role": "system", "content": system}, {"role": "user", "content": text}])
            if not r.choices:
                raise RuntimeError(f"{self.model} returned no answer")
            choice = r.choices[0]
            # Some open models put their reasoning in the answer.
            out = re.sub(r"^\s*<think>.*?</think>", "", choice.message.content or "", flags=re.S).strip()
            if choice.finish_reason != "stop" or not out:
                raise RuntimeError(f"{self.model} stopped without a usable answer ({choice.finish_reason})")
            if not schema:
                return out
            try:
                return schema.model_validate_json(out[out.find("{"):out.rfind("}") + 1])
            except ValidationError:
                if attempt == 2:
                    raise RuntimeError(f"{self.model} did not return a valid verdict, even on a second try. "
                                       "Try a more capable model.") from None

    def cost(self):
        return None


def connect(env=os.environ):
    """Claude, unless DEBATE_BASE_URL names another provider."""
    base_url, model, key = (env.get(f"DEBATE_{name}") for name in ("BASE_URL", "MODEL", "API_KEY"))
    if not base_url:
        if key:
            raise RuntimeError("DEBATE_API_KEY needs DEBATE_BASE_URL. For Claude, set ANTHROPIC_API_KEY instead.")
        return Claude(model=model or DEFAULT_MODEL)
    if not model or not key:
        raise RuntimeError("DEBATE_BASE_URL also needs DEBATE_MODEL and DEBATE_API_KEY. See 'Use another model' in README.md.")
    return OpenAICompatible(base_url, model, key)


def as_text(speeches):
    return "\n\n".join(f"<speech round=\"{s['round']}\" speaker=\"{s['speaker']}\">\n{s['text']}\n</speech>" for s in speeches)


def debate(sheet, llm, say=print):
    shared = f"{HOUSE_RULES}\n\n<fact_sheet>\n{factsheet.render(sheet)}\n</fact_sheet>"
    checker, speeches = Checker(sheet["facts"]), []

    for name, task in ROUNDS:
        say(f"\n=== {name} ===")
        so_far = f"The debate so far:\n\n{as_text(speeches)}\n\n" if speeches else ""

        def speak(role):
            system = [{"type": "text", "text": shared, "cache_control": {"type": "ephemeral"}},
                      {"type": "text", "text": ROLES[role]}]
            return llm.ask(system, f"{so_far}{name}. {task}", "medium")

        # All four speak at once, seeing only earlier rounds, so nobody gains from going last.
        with ThreadPoolExecutor(len(ROLES)) as pool:
            texts = list(pool.map(speak, ROLES))
        for role, text in zip(ROLES, texts):
            flags = checker.check(text)
            speeches.append({"round": name, "speaker": role, "text": text, "flags": flags})
            say(f"\n{role.upper()}: {text}")
            for f in flags:
                say(f"   ! {f['kind']} {f['detail']}")

    say("\n=== Judge ===")
    flags = [f"- {s['speaker']}, {s['round']}: {f['kind']} {f['detail']}" for s in speeches for f in s["flags"]]
    verdict = llm.ask(
        JUDGE,
        f"<fact_sheet>\n{factsheet.render(sheet)}\n</fact_sheet>\n\n{as_text(speeches)}\n\n"
        f"<fact_check_flags>\n{chr(10).join(flags) or 'None'}\n</fact_check_flags>\n\nScore the speakers and give your forecast.",
        "high", Verdict)
    return speeches, verdict.model_dump()


def scores_table(v):
    rows = ["| Speaker | Evidence | Logic | Accuracy | Total /30 | Why |", "|---|---|---|---|---|---|"]
    for role in sorted(ROLES, key=lambda r: -sum(v[r.lower()][k] for k in ("evidence", "logic", "accuracy"))):
        s = v[role.lower()]
        comment = s["comment"].replace("|", "/").replace("\n", " ")
        rows.append(f"| {role} | {s['evidence']} | {s['logic']} | {s['accuracy']} | "
                    f"{s['evidence'] + s['logic'] + s['accuracy']} | {comment} |")
    return "\n".join(rows)


def transcript(sheet, speeches, v):
    word, confidence = call(v)
    out = [f"# {sheet['name']} ({sheet['ticker']}): the debate",
           f"*Data as of {sheet['as_of']}. The four analysts and the judge are AI agents. This is not investment advice.*"]
    if sheet["fictional"]:
        out.append("**Demo: this company and all its figures are invented.**")
    out += [f"## Verdict: {word}, {confidence:.0%} confidence",
            "Chance of beating " + sheet["benchmark"]["ticker"] + ": "
            + ", ".join(f"{v[f'prob_beats_{m}m']:.0%} over {m} months" for m in MONTHS) + ".",
            v["reasoning"], f"**What would change the judge's mind:** {v['would_change_my_mind']}", scores_table(v)]
    current = None
    for s in speeches:
        if s["round"] != current:
            current = s["round"]
            out.append(f"## {current}")
        out.append(f"### {s['speaker']}\n\n{s['text']}")
        if s["flags"]:
            out.append("\n".join(f"> Fact check: {f['kind'].replace('_', ' ').lower()}. {f['detail']}" for f in s["flags"]))
    out.append("## Fact sheet\n\n" + "\n".join(
        f"- **{f['id']}** {f['label']}: {factsheet.show(f['value'], f['unit'])} ({f['source']}, {f['as_of']})" for f in sheet["facts"]))
    return "\n\n".join(out) + "\n"


def add_months(d, n):
    y, m = divmod(d.month - 1 + n, 12)
    for day in range(d.day, 0, -1):  # 30 Nov + 3 months -> 28 Feb
        try:
            return date(d.year + y, m + 1, day)
        except ValueError:
            pass


def log_verdict(sheet, v, folder, model):
    start = date.fromisoformat(sheet["as_of"])
    word, confidence = call(v)
    entry = {"ticker": sheet["ticker"], "benchmark": sheet["benchmark"]["ticker"], "start": sheet["as_of"],
             "price": sheet["price"], "benchmark_price": sheet["benchmark"]["price"], "verdict": word, "confidence": confidence,
             "forecasts": [{"check_on": add_months(start, m).isoformat(), "months": m, "prob_beats": v[f"prob_beats_{m}m"]}
                           for m in MONTHS],
             "model": model, "run": folder.name}
    with LOG.open("a") as f:
        f.write(json.dumps(entry) + "\n")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("stock", help="a US ticker, or the path of a saved fact sheet (.json)")
    ap.add_argument("--fetch-only", action="store_true", help="save the fact sheet and stop")
    a = ap.parse_args()
    llm = None if a.fetch_only else connect()  # before fetching, so bad settings fail at once

    if a.stock.endswith(".json"):
        sheet = json.loads(Path(a.stock).read_text())
    else:
        sheet = factsheet.fetch(a.stock)
        path = HERE / "sheets" / f"{sheet['ticker']}-{sheet['as_of']}.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(sheet, indent=1))
        print(f"Fact sheet: {path}")
    if a.fetch_only:
        print(factsheet.render(sheet))
        return

    speeches, verdict = debate(sheet, llm)
    folder = HERE / "runs" / f"{sheet['ticker']}-{datetime.now():%Y%m%d-%H%M%S}"
    folder.mkdir(parents=True)
    (folder / "debate.json").write_text(json.dumps(
        {"model": llm.model, "sheet": sheet, "speeches": speeches, "verdict": verdict}, indent=1))
    (folder / "transcript.md").write_text(transcript(sheet, speeches, verdict))
    if not sheet["fictional"]:
        log_verdict(sheet, verdict, folder, llm.model)

    word, confidence = call(verdict)
    print(f"\nVERDICT: {word}, {confidence:.0%} confidence\n{verdict['reasoning']}\n\n{scores_table(verdict)}")
    print(f"\nTranscript: {folder / 'transcript.md'}")
    cost = llm.cost()
    print(f"API cost: about ${cost:.2f}" if cost is not None else f"API cost: see your provider's dashboard ({llm.model})")


if __name__ == "__main__":
    try:
        main()
    except anthropic.AuthenticationError:
        sys.exit("Claude rejected the credentials. Check ANTHROPIC_API_KEY.")
    except anthropic.RateLimitError:
        sys.exit("Rate limited, even after retries. Try again in a few minutes.")
    except anthropic.APIStatusError as e:
        sys.exit(f"Claude API error {e.status_code}: {e.message}")
    except anthropic.APIConnectionError as e:
        sys.exit(f"Could not reach the Claude API: {e}")
    except openai.AuthenticationError:
        sys.exit("The provider rejected the key. Check DEBATE_API_KEY and DEBATE_BASE_URL.")
    except openai.RateLimitError as e:
        sys.exit(f"The provider refused more requests (rate limit or no credit): {e.message}")
    except openai.APIStatusError as e:
        sys.exit(f"Provider error {e.status_code}: {e.message}")
    except openai.APIConnectionError as e:
        sys.exit(f"Could not reach the provider at DEBATE_BASE_URL: {e}")
    except TypeError as e:
        if "authentication method" not in str(e):
            raise
        sys.exit("Not signed in to the Claude API. See 'Set up' in README.md.")
    except (LookupError, RuntimeError) as e:
        sys.exit(str(e))
