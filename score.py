"""Checks past forecasts against what happened. Reads verdicts.jsonl, never changes it, and adds to results.jsonl."""
import json
from collections import defaultdict
from datetime import date, timedelta

MIN_FORECASTS = 30  # below this the report says it proves little


def read(path):
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.exists() else []


def yahoo_closes(ticker, start):
    """{date: close adjusted for dividends and splits}, so the change between two dates is the total return."""
    import yfinance as yf

    closes = yf.Ticker(ticker).history(start=start.isoformat(), auto_adjust=True)["Close"].dropna()
    return {day.date(): float(price) for day, price in closes.items()}


def outcome(stock, bench, start, check_on, today):
    """Returns (result, problem). Both are None while the check date has no finished trading day yet."""
    ended = sorted(d for d in bench if check_on <= d < today)  # a weekend or holiday moves to the next trading day
    if not ended:
        return None, None
    days = sorted(d for d in stock if d in bench)
    first = next((d for d in days if d >= start), None)
    last = next((d for d in days if check_on <= d < today), None)
    if first is None or first > start + timedelta(days=7):
        return None, f"no prices from {start}"
    if last is None or last > ended[0] + timedelta(days=7):
        # A single missing day can still arrive; a week without prices means the stock stopped trading.
        return None, f"no prices after {check_on}" if today > check_on + timedelta(days=7) else None
    stock_return, bench_return = stock[last] / stock[first] - 1, bench[last] / bench[first] - 1
    return {"from": first.isoformat(), "to": last.isoformat(), "stock_return": round(stock_return, 6),
            "benchmark_return": round(bench_return, 6), "beat": stock_return > bench_return}, None


def score(log, results_path, today=None, closes=yahoo_closes):
    """Scores what is due and not scored yet. Returns (all results, problems, dates still to come)."""
    today = today or date.today()
    results = read(results_path)
    done = {(r["run"], r["months"]) for r in results}
    due, waiting = defaultdict(list), []
    for entry in log:
        for f in entry["forecasts"]:
            if (entry["run"], f["months"]) not in done:
                if date.fromisoformat(f["check_on"]) < today:
                    due[entry["ticker"], entry["benchmark"]].append((entry, f))
                else:
                    waiting.append(f["check_on"])

    problems, benches = [], {}
    for (ticker, benchmark), items in due.items():
        try:
            earliest = min(date.fromisoformat(e["start"]) for e, _ in items)
            if benchmark not in benches:
                benches[benchmark] = closes(benchmark, min(date.fromisoformat(e["start"]) for g in due.values() for e, _ in g))
            stock = closes(ticker, earliest)
        except Exception as e:  # yfinance raises many kinds
            problems.append(f"{ticker}: {type(e).__name__}: {str(e)[:150]}")
            continue
        for entry, f in items:
            found, problem = outcome(stock, benches[benchmark], date.fromisoformat(entry["start"]),
                                     date.fromisoformat(f["check_on"]), today)
            if problem:
                problems.append(f"{ticker}, {f['months']} months from {entry['start']}: {problem}")
            elif found:
                row = {"run": entry["run"], "ticker": ticker, "model": entry.get("model", "unknown"), "months": f["months"],
                       "prob_beats": f["prob_beats"], "prob_sheet_only": f.get("prob_sheet_only"), **found}
                with results_path.open("a") as out:
                    out.write(json.dumps(row) + "\n")
                results.append(row)
            else:
                waiting.append(f["check_on"])
    return results, problems, sorted(waiting)


def brier(rows, field="prob_beats"):
    """Average squared error: 0 is perfect, always saying 50% gives 0.25."""
    return sum((r[field] - r["beat"]) ** 2 for r in rows) / len(rows)


def table(heads, rows):
    return "\n".join(["| " + " | ".join(heads) + " |", "|" + "---|" * len(heads)] + ["| " + " | ".join(map(str, r)) + " |" for r in rows])


def report(results, problems, waiting):
    out = ["# Track record"]
    if not results:
        out.append("No forecast is due yet." if not problems else "Nothing could be scored.")
    else:
        stocks = len({r["ticker"] for r in results})
        out.append(f"{len(results)} forecast{'s' * (len(results) != 1)} scored, on {stocks} stock{'s' * (stocks != 1)}. "
                   f"The stock beat the benchmark in {sum(r['beat'] for r in results) / len(results):.0%} of them.")
        if len(results) < MIN_FORECASTS:
            out.append(f"**Fewer than {MIN_FORECASTS} forecasts: too few to show skill either way.**")
        out.append("Brier score: 0 is perfect, always saying 50% gives 0.25, and lower is better. "
                   "Forecasts on the same stock over the same months rise and fall together, so they count for less than they seem.")

        groups = defaultdict(list)
        for r in results:
            groups[r["model"], r["months"]].append(r)
        out.append("## By model and period\n\n" + table(
            ["Model", "Months", "Forecasts", "Average forecast", "Beat the benchmark", "Brier score"],
            [(model, months, len(g), f"{sum(r['prob_beats'] for r in g) / len(g):.0%}", f"{sum(r['beat'] for r in g) / len(g):.0%}",
              f"{brier(g):.3f}") for (model, months), g in sorted(groups.items())]))

        bands = defaultdict(list)
        for r in results:
            bands[min(int(r["prob_beats"] * 10 + 1e-9), 9)].append(r)
        out.append("## When it said X%, how often did it happen?\n\n" + table(
            ["Forecast", "Forecasts", "Happened"],
            [(f"{b * 10}% to {b * 10 + 10}%", len(g), f"{sum(r['beat'] for r in g) / len(g):.0%}") for b, g in sorted(bands.items())]))

        both = [r for r in results if r.get("prob_sheet_only") is not None]
        if both:
            out.append("## Does the debate help?\n\nThe same judge also forecast from the fact sheet alone, on the same stocks.\n\n" + table(
                ["Forecast from", "Forecasts", "Brier score"],
                [("Debate", len(both), f"{brier(both):.3f}"), ("Fact sheet alone", len(both), f"{brier(both, 'prob_sheet_only'):.3f}")]))
    if waiting:
        out.append(f"{len(waiting)} more to come. The next is due on {waiting[0]}.")
    if problems:
        out.append("## Could not be scored\n\n" + "\n".join(f"- {p}" for p in problems)
                   + "\n\nThese are left out above. Companies that failed or were bought can be among them, which flatters or hurts the record.")
    return "\n\n".join(out) + "\n"
