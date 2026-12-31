"""Makes one web page out of every debate in runs/. Makes no model calls and needs no network.

  python summary.py          write runs/summary.html
  python summary.py --open   and open it in the browser
"""
import argparse
import base64
import hashlib
import sys
import webbrowser
from collections import defaultdict
from datetime import datetime
from html import escape as esc

import debate
import page
import prices
import score

CSS = page.CSS + """
main,header{max-width:1360px}
.scroll{overflow-x:auto}
#all th,#all td{padding:10px 8px}
#all td{white-space:nowrap;font-variant-numeric:tabular-nums}
#all .n{text-align:right}
#all .name{white-space:normal;min-width:min(100%,200px)}
#all td small{display:block;font-size:14px;color:var(--soft)}
#all .name span{display:block;font-size:14px;font-weight:400;color:var(--soft)}
#all td.main{font-weight:700;font-size:22px;line-height:1.2}
#all tr.beats td.main{color:var(--red)}
thead button{all:unset;cursor:pointer;font-weight:700;text-decoration:underline;text-underline-offset:3px}
thead button:focus-visible{outline:3px solid var(--red)}
th[aria-sort=ascending] button::after{content:" \\2191"}
th[aria-sort=descending] button::after{content:" \\2193"}
code{font-size:15px;overflow-wrap:anywhere}
summary span{font-size:16px;font-weight:400;color:var(--soft)}
@media(max-width:640px){#all tr{display:grid;grid-template-columns:1fr 1fr}#all .name{grid-column:1/-1}#all .n{text-align:left}#all td{white-space:normal}
#all td:empty{display:none}}
"""

JS = """
{
const body = document.querySelector('#all tbody');
for (const button of document.querySelectorAll('#all thead button')) {
  button.addEventListener('click', () => {
    const th = button.closest('th'), i = th.cellIndex;
    const up = th.getAttribute('aria-sort') === 'descending' || (!th.hasAttribute('aria-sort') && th.dataset.first === 'up');
    for (const other of th.parentElement.cells) other.removeAttribute('aria-sort');
    th.setAttribute('aria-sort', up ? 'ascending' : 'descending');
    const key = row => row.cells[i].dataset.v;
    const rows = [...body.rows].sort((a, b) => {
      const x = key(a), y = key(b);
      if (x === '' || y === '') return (x === '') - (y === '');
      const order = isNaN(x) || isNaN(y) ? x.localeCompare(y) : x - y;
      return up ? order : -order;
    });
    body.append(...rows);
  });
}
}
"""

VERDICTS = {"BEATS the benchmark": "Beats", "LAGS the benchmark": "Lags", "NO EDGE": "No edge"}


def started(folder):
    """When the debate began, from the name of its folder: ACME-20261231-104435, perhaps with -2 on the end."""
    parts = folder.name.split("-")
    for i in range(len(parts) - 1):
        try:
            return datetime.strptime(f"{parts[i]}-{parts[i + 1]}", "%Y%m%d-%H%M%S")
        except ValueError:
            pass
    return datetime.fromtimestamp((folder / "debate.json").stat().st_mtime)


def load(runs):
    """Returns ([(folder, state)] newest first, [names that can't be read])."""
    found, broken = [], []
    for path in runs.glob("*/debate.json"):
        try:
            state = debate.load_run(path.parent)
            debate.duration(state["seconds"])
            if state["verdict"]:
                debate.call(state["verdict"])
            found.append((path.parent, state))
        except (OSError, ValueError, KeyError, TypeError):
            broken.append(path.parent.name)
    return sorted(found, key=lambda r: started(r[0]), reverse=True), sorted(broken)


def flags(state):
    return sum(len(s["flags"]) for s in state["speeches"])


def _cell(shown, value="", kind=""):
    return f'<td class="{kind}" data-v="{esc(str(value))}">{shown}</td>'


def all_table(done, outcomes):
    """Every finished debate, best 12-month forecast first. Each cell carries the value it sorts by."""
    priced = any(prices.ranges(state) for _, state in done)
    heads = [("Stock", "up"), ("Verdict", "up"), *((f"{m} months", "down") for m in debate.MONTHS), ("12 months, sheet alone", "down"),
             *([("Price then", "down"), ("Low, to buy", "down"), ("High, to sell", "down")] if priced else []),
             *([("What happened", "up")] if outcomes else []), ("Flags", "down"), ("Time", "down"), ("Cost", "down"), ("Run", "down")]
    labels, rows = [h for h, _ in heads], []
    for folder, state in sorted(done, key=lambda r: -r[1]["verdict"]["prob_beats_12m"]):
        v, sheet, when = state["verdict"], state["sheet"], started(folder)
        word = VERDICTS[debate.call(v)[0]]
        alone = (state["baseline"] or {}).get("prob_beats_12m")
        demo = " (invented)" if sheet["fictional"] and "invented" not in sheet["name"] else ""
        cells = [_cell(f'<a href="{esc(folder.name)}/transcript.html">{esc(sheet["ticker"])}</a><span>{esc(sheet["name"])}{demo}</span>'
                       f'<span>{esc(str(state["model"]).split("/")[-1])}</span>', sheet["ticker"], "name"),
                 _cell(word, word)]
        cells += [_cell(f"{v[f'prob_beats_{m}m']:.0%}", v[f"prob_beats_{m}m"], "n main" if m == 12 else "n") for m in debate.MONTHS]
        cells.append(_cell("" if alone is None else f"{alone:.0%}", "" if alone is None else alone, "n"))
        if priced:
            average, now = prices.average(state), sheet["price"]
            cells.append(_cell(f"${now:,.2f}", now, "n"))
            # Shown in dollars, sorted by the distance from the share price, so that stocks can be compared.
            cells += [_cell(f"${average[k]:,.2f}<small>{prices.against(average[k], now)}</small>", average[k] / now, "n") if average
                      else _cell("", "", "n") for k in ("low", "high")]
        if outcomes:
            happened = ", ".join(f"{'beat' if beat else 'lagged'} over {m} months" for m, beat in sorted(outcomes.get(folder.name, {}).items()))
            cells.append(_cell(happened, happened))
        cells += [_cell(flags(state), flags(state), "n"),
                  _cell(debate.duration(state["seconds"]) or "", "" if state["seconds"] is None else state["seconds"], "n"),
                  _cell("" if state["cost"] is None else f"${state['cost']:.2f}", "" if state["cost"] is None else state["cost"], "n"),
                  _cell(f"{when.day} {when:%b, %H:%M}", when.timestamp())]
        cells = [c.replace("<td ", f'<td data-l="{esc(label)}" ', 1) for c, label in zip(cells, labels)]
        rows.append(f'<tr class="{word.split()[0].lower()}">{"".join(cells)}</tr>')
    head = "".join(f'<th data-first="{first}"{" aria-sort=descending" if h == "12 months" else ""}><button type="button">{h}</button></th>'
                   for h, first in heads)
    return f'<div class="scroll"><table id="all" class="stack"><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>'


def models_table(runs):
    groups = defaultdict(list)
    for _, state in runs:
        groups[str(state["model"])].append(state)
    rows = []
    for model, states in sorted(groups.items()):
        done = [s for s in states if s["verdict"]]
        times = [s["seconds"] for s in done if s["seconds"] is not None]
        rows.append((esc(model), len(states), len(done),
                     f"{sum(map(flags, done)) / len(done):.0f}" if done else "",
                     debate.duration(sum(times) / len(times)) if times else "not recorded"))
    return page._table(["Model", "Debates", "With a verdict", "Flags per debate", "Time per debate"], rows, "stack")


def reasons(done):
    out = ""
    for folder, state in sorted(done, key=lambda r: (r[1]["sheet"]["ticker"], -started(r[0]).timestamp())):
        v, when = state["verdict"], started(folder)
        totals = sorted(((sum(v[r.lower()][k] for k in ("evidence", "logic", "accuracy")), r) for r in debate.ROLES), reverse=True)
        out += (f'<details><summary>{esc(state["sheet"]["ticker"])} <span>{v["prob_beats_12m"]:.0%} over 12 months, {when.day} {when:%b %H:%M}'
                f'</span></summary><p>{esc(v["reasoning"])}</p><p><strong>What would change the judge\'s mind:</strong> '
                f'{esc(v["would_change_my_mind"])}</p><p class="soft">Speakers\' scores out of 30: '
                + ", ".join(f"{r} {n}" for n, r in totals)
                + f'. Data as of {esc(state["sheet"]["as_of"])}.</p>'
                + (page._table(prices.HEADS, prices.rows(state), "stack") if prices.ranges(state) else "") + f'<p><a href="{esc(folder.name)}/transcript.html">Read the debate</a></p></details>')
    return out


def render(runs, broken, results, now):
    done, unfinished = [r for r in runs if r[1]["verdict"]], [r for r in runs if not r[1]["verdict"]]
    stocks = len({s["sheet"]["ticker"] for _, s in runs})
    counts = defaultdict(int)
    for _, state in done:
        counts[VERDICTS[debate.call(state["verdict"])[0]]] += 1
    benchmarks = " or ".join(sorted({s["sheet"]["benchmark"]["ticker"] for _, s in runs}))
    title = f"{counts['Beats']} of {len(done)} debates expect the stock to beat {benchmarks}" if done else "No debate has a verdict yet"
    outcomes = defaultdict(dict)
    for r in results:
        outcomes[r["run"]][r["months"]] = r["beat"]
    outcomes = {name: o for name, o in outcomes.items() if name in {f.name for f, _ in done}}

    parts = []
    note = ("<p>Low and high are the average of the lowest and highest price the analysts expect over the 12 months after the debate. "
            "They sort by their distance from the share price then. Blank means the debate was run before prices were asked for, or none were given.</p>"
            if any(prices.ranges(s) for _, s in done) else "")
    if done:
        parts.append(f"<h2>Every verdict</h2><p>The percentages are the chance of beating {esc(benchmarks)}. "
                     f"Choose a heading to sort by it, or a stock to read its debate.</p><p>A flag means code could not match a figure to the fact sheet. "
                     f"It is a reason to look, not proof of a mistake. Debates run before 31 December 2026 at midday have many false ones.</p>{note}{all_table(done, outcomes)}")
    if unfinished:
        rows = "".join(f"<tr><th scope=\"row\">{esc(s['sheet']['ticker'])}</th><td data-l=\"Model\">{esc(str(s['model']))}</td>"
                       f"<td data-l=\"Got as far as\">{len(s['speeches']) + len(s['pending'])} of {len(debate.ROUNDS) * len(debate.ROLES)} speeches</td>"
                       f"<td data-l=\"To finish it\"><code>python debate.py --resume {esc(f.name)}</code></td></tr>" for f, s in unfinished)
        parts.append('<h2>No verdict yet</h2><table class="stack"><thead><tr><th>Stock</th><th>Model</th><th>Got as far as</th><th>To finish it</th></tr></thead>'
                     f"<tbody>{rows}</tbody></table>")
    if len({str(s["model"]) for _, s in runs}) > 1:
        parts.append(f"<h2>By model</h2>{models_table(runs)}")
    if done:
        parts.append(f"<h2>Why, stock by stock</h2>{reasons(done)}")
    if broken:
        parts.append(f"<h2>Could not be read</h2><p>{esc(', '.join(broken))}</p>")

    script = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{script}'; base-uri 'none'; form-action 'none'">
<title>All debates</title>
<style>{CSS}</style>
</head>
<body>
<header>
<h1>{esc(title)}</h1>
<p class="soft">{len(runs)} debate{'s' * (len(runs) != 1)} on {stocks} stock{'s' * (stocks != 1)}: {counts['Beats']} beats, {counts['Lags']} lags, {counts['No edge']} no edge, {len(unfinished)} without a verdict. Made {now.day} {now:%B %Y at %H:%M}.</p>
<p class="notice">The analysts and judges are AI agents. This is not investment advice.</p>
</header>
<main>
{"".join(parts)}
<footer></footer>
</main>
<script>{JS}</script>
</body>
</html>
"""


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--open", action="store_true", help="open the page in the browser")
    a = ap.parse_args()
    runs, broken = load(debate.RUNS)
    if not runs:
        sys.exit(f"No debates in {debate.RUNS} yet." + (f" Could not read: {', '.join(broken)}" if broken else ""))
    path = debate.RUNS / "summary.html"
    path.write_text(render(runs, broken, score.read(debate.RESULTS), datetime.now()), encoding="utf-8")
    print(f"{len(runs)} debates: {path}")
    if broken:
        print(f"Could not read: {', '.join(broken)}", file=sys.stderr)
    if a.open:
        webbrowser.open(path.resolve().as_uri())


if __name__ == "__main__":
    main()
