"""Turns a finished debate into one self-contained web page: no outside files, no network, works on a phone.

Headlines, filings and speeches are other people's text, so everything goes through esc() before it reaches the page.
"""
import base64
import hashlib
import re
from html import escape as esc

import prices
from factsheet import show

FACT = re.compile(r"\bF\d+\b")

CSS = """
:root{color-scheme:light dark;--bg:light-dark(#e7e4df,#171513);--panel:light-dark(#fff,#211e1b);--ink:light-dark(#141210,#f1ede7);
--soft:light-dark(#5b554e,#b3aba1);--rule:light-dark(#141210,#8d857b);--line:light-dark(#d2cdc5,#3b3631);--red:light-dark(#b8311a,#ff8a70);
--tint:light-dark(#fbe6e0,#43241d)}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--ink);font:17px/1.6 "Schibsted Grotesk","Helvetica Neue",Arial,sans-serif;overflow-x:clip}
main,header{max-width:1080px;margin:auto;padding:0 max(5vw,16px)}
header{padding-top:clamp(28px,5vw,64px)}
h1{font-size:clamp(34px,6vw,52px);line-height:1.05;margin:0 0 12px;letter-spacing:-.02em;text-wrap:balance}
h2{font-size:26px;line-height:1.2;margin:56px 0 14px}
h3{font-size:18px;margin:0 0 4px}
p{max-width:68ch;margin:0 0 14px;overflow-wrap:break-word}
a{color:inherit}
.soft{color:var(--soft)}
.notice{border-block:1px solid var(--rule);padding:10px 0;max-width:none}
table{border-collapse:collapse;width:100%;background:var(--panel)}
th,td{text-align:left;vertical-align:top;padding:10px 14px;border-bottom:1px solid var(--line);overflow-wrap:break-word}
thead th{border-bottom:2px solid var(--rule);font-size:15px}
.odds{margin:28px 0;border-top:4px solid var(--ink)}
.odds td,.odds thead th+th{text-align:right;font-variant-numeric:tabular-nums}
.odds .main td{font-size:clamp(28px,7vw,60px);font-weight:700;line-height:1.1;letter-spacing:-.03em}
.odds .main td:last-child{color:var(--red)}
.num{font-variant-numeric:tabular-nums}
details{border-top:2px solid var(--rule)}
details:last-of-type{border-bottom:2px solid var(--rule)}
summary{cursor:pointer;font-size:22px;font-weight:700;padding:14px 0;min-height:44px}
.round{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,420px),1fr));gap:16px;padding-bottom:24px}
article{background:var(--panel);padding:18px 20px}
article p:last-child{margin-bottom:0}
.fact{color:var(--red);font-weight:600;text-decoration:underline;text-underline-offset:3px;padding:4px 1px}
.calc{color:var(--soft);font-size:15px}
mark{background:var(--tint);color:inherit;box-decoration-break:clone;-webkit-box-decoration-break:clone}
.flag{display:block;font-size:14px;line-height:1.45;color:var(--red);margin:2px 0 6px}
#card{position:absolute;z-index:2;max-width:min(340px,calc(100vw - 32px));background:var(--ink);color:var(--bg);padding:10px 14px;font-size:15px;line-height:1.45}
#card[hidden]{display:none}
:target td{background:var(--tint)}
:focus-visible{outline:3px solid var(--red);outline-offset:2px}
footer{padding:48px 0}
@media(max-width:640px){body{font-size:16px}th,td{padding:8px 10px}
.stack thead{display:none}.stack tr{display:block;padding:10px 0;border-bottom:1px solid var(--line)}.stack td,.stack th{display:block;border:0;padding:2px 12px}
.stack td[data-l]::before{content:attr(data-l) ": ";color:var(--soft)}}
@media print{details>*{display:block}body{background:#fff}}
"""

JS = """
{
const card = document.getElementById('card');
let pinned = null;
const hide = () => { card.hidden = true; pinned = null; };
const open = a => {
  const row = document.getElementById(a.hash.slice(1));
  if (!row) return false;
  card.textContent = row.dataset.say;
  card.hidden = false;
  const r = a.getBoundingClientRect(), w = card.offsetWidth;
  card.style.left = scrollX + Math.max(16, Math.min(r.left, document.documentElement.clientWidth - w - 16)) + 'px';
  card.style.top = scrollY + r.bottom + 6 + 'px';
  return true;
};
for (const a of document.querySelectorAll('.fact')) {
  a.addEventListener('mouseenter', () => { if (!pinned) open(a); });
  a.addEventListener('mouseleave', () => { if (!pinned) hide(); });
  a.addEventListener('click', e => {
    if (pinned === a) { e.preventDefault(); hide(); return; }
    if (open(a)) { e.preventDefault(); pinned = a; }
  });
}
document.addEventListener('click', e => { if (!e.target.closest('.fact, #card')) hide(); });
document.addEventListener('keydown', e => { if (e.key === 'Escape') hide(); });
}
"""


def _inline(text, known):
    """Escape a run of text, link its fact IDs and set its sums in a quieter colour."""
    out = []
    for part in re.split(r"(\[[^\[\]]*\bcalc:[^\[\]]*\])", text):
        html = FACT.sub(lambda m: f'<a class="fact" href="#{m[0]}">{m[0]}</a>' if m[0] in known else m[0], esc(part))
        out.append(f'<span class="calc">{html}</span>' if part.startswith("[") and "calc:" in part else html)
    return "".join(out)


def _note(flag):
    return f"{flag['kind'].replace('_', ' ').lower()}. {flag['detail']}"


def speech(text, flags, known):
    """A speech as paragraphs, with each fact-check flag straight after the sentence it is about."""
    marks = []  # [start, end, notes], merged where they overlap
    for f in sorted((f for f in flags if f.get("span")), key=lambda f: f["span"]):
        start, end = f["span"]
        if marks and start < marks[-1][1]:
            marks[-1][1] = max(marks[-1][1], end)
            marks[-1][2].append(_note(f))
        else:
            marks.append([start, end, [_note(f)]])
    out = []
    for para in re.finditer(r"(?:(?!\n\s*\n).)+", text, re.S):
        at, end, html = para.start(), para.end(), ""
        for a, b, notes in marks:
            a, last = max(a, at), b <= end
            b = min(b, end)
            if a < b:
                html += _inline(text[at:a], known) + f"<mark>{_inline(text[a:b], known)}</mark>"
                if last:
                    html += "".join(f'<span class="flag">Fact check: {esc(n)}</span>' for n in notes)
                at = b
        html += _inline(text[at:end], known)
        if html.strip():
            out.append(f"<p>{html.strip()}</p>")
    loose = [f for f in flags if not f.get("span")]  # debates saved by older versions
    out += [f'<span class="flag">Fact check: {esc(_note(f))}</span>' for f in loose]
    return "\n".join(out)


def _table(heads, rows, kind=""):
    """rows of ready-made HTML; the first cell of each is its heading."""
    body = "".join("<tr>" + "".join(f'<th scope="row">{c}</th>' if i == 0 else f'<td data-l="{esc(heads[i])}">{c}</td>' for i, c in enumerate(row))
                   + "</tr>" for row in rows)
    return f'<table class="{kind}"><thead><tr>{"".join(f"<th>{esc(h)}</th>" for h in heads)}</tr></thead><tbody>{body}</tbody></table>'


def _odds(state, months):
    v, bench = state["verdict"], state["sheet"]["benchmark"]["ticker"]
    lines = [("The debate", v, "main")]
    if state.get("baseline"):
        lines.append(("Fact sheet alone, no debate", state["baseline"], ""))
    if state.get("previous"):
        lines.append((f"Last debate, {state['previous']['as_of']}", state["previous"]["forecast"], ""))
    rows = "".join(f'<tr class="{kind}"><th scope="row">{esc(name)}</th>'
                   + "".join(f"<td>{p[f'prob_beats_{m}m']:.0%}</td>" for m in months) + "</tr>" for name, p, kind in lines)
    if v.get("spread"):
        rows += (f"<tr><th scope=\"row\">Range across {int(v['judges'])} judges</th>"
                 + "".join("<td>{:.0%} to {:.0%}</td>".format(*v["spread"][str(m)]) for m in months) + "</tr>")
    heads = "".join(f"<th>{m} months</th>" for m in months)
    return f'<table class="odds"><thead><tr><th>Chance of beating {esc(bench)}</th>{heads}</tr></thead><tbody>{rows}</tbody></table>'


def _facts(sheet):
    rows = []
    for f in sheet["facts"]:
        value, source = show(f["value"], f["unit"]), f"{f['source']}, {f['as_of']}"
        linked = (f'<a href="{esc(f["url"])}" rel="noopener noreferrer">{esc(source)}</a>' if str(f.get("url", "")).startswith("https://")
                  else esc(source))
        say = f"{f['label']}: {value} ({source})"
        rows.append(f'<tr id="{esc(f["id"])}" data-say="{esc(say)}"><th scope="row">{esc(f["id"])}</th><td>{esc(f["label"])}</td>'
                    f'<td class="num">{esc(value)}</td><td class="soft">{linked}</td></tr>')
    missing = f"<p>Not available: {esc('; '.join(sheet['missing']))}.</p>" if sheet.get("missing") else ""
    return ('<table class="stack"><thead><tr><th>ID</th><th>Fact</th><th>Figure</th><th>Source</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table>{missing}')


def render(state, word, months, roles, took=None):
    """The whole page. `word` is the verdict in words, as in the transcript; `took` is the time taken, in words."""
    sheet, v = state["sheet"], state["verdict"]
    known, bench = {f["id"] for f in sheet["facts"]}, sheet["benchmark"]["ticker"]
    headline = {"BEATS the benchmark": f"likely to beat {bench}", "LAGS the benchmark": f"likely to lag {bench}"}.get(word, f"no edge over {bench}")

    def total(role):
        return sum(v[role.lower()][k] for k in ("evidence", "logic", "accuracy"))
    scores = _table(["Speaker", "Evidence", "Logic", "Accuracy", "Total of 30", "Why"], [
        (role, v[role.lower()]["evidence"], v[role.lower()]["logic"], v[role.lower()]["accuracy"], total(role), esc(v[role.lower()]["comment"]))
        for role in sorted(roles, key=lambda r: -total(r))], "stack")

    rounds, names = "", list(dict.fromkeys(s["round"] for s in state["speeches"]))
    for i, name in enumerate(names):
        said = [s for s in state["speeches"] if s["round"] == name]
        flags = sum(len(s["flags"]) for s in said)
        count = f' <span class="flag">{flags} fact-check flag{"s" * (flags != 1)}</span>' if flags else ""
        rounds += (f'<details{" open" if i == 0 else ""}><summary>{esc(name)}{count}</summary><div class="round">'
                   + "".join(f"<article><h3>{esc(s['speaker'])}</h3>{speech(s['text'], s['flags'], known)}"
                             + (f"<p><strong>{esc(prices.line(s['range']))}</strong></p>" if s.get("range") else "") + "</article>" for s in said) + "</div></details>")

    priced = ""
    if prices.ranges(state):
        priced = f"<h2>What price each analyst expects</h2><p>{esc(prices.intro(state))}</p>{_table(prices.HEADS, prices.rows(state), 'stack')}"

    changed = ""
    if state.get("previous"):
        previous = state["previous"]
        answer = {"yes": "This has happened.", "no": "This has not happened."}.get(v["trigger_happened"], "The fact sheet does not settle this.")
        moved = "".join(f"<li>{esc(c)}</li>" for c in previous["changes"]) or "<li>No figure on the sheet moved much.</li>"
        changed = (f"<h2>What changed since {esc(previous['as_of'])}</h2><p>Last time, this would have changed the judge's mind: "
                   f"{esc(previous['trigger'])}</p><p><strong>{answer}</strong> {esc(v['trigger_note'])}</p><ul>{moved}</ul>")

    asked = "".join(f"<article><p><strong>{esc(q['question'])}</strong></p><h3>{esc(q['speaker'])}</h3>{speech(q['text'], q['flags'], known)}</article>"
                    for q in state.get("follow_ups", []))
    if asked:
        asked = f'<h2>Questions afterwards</h2><p>Asked after the verdict, so none of this affected the forecast.</p><div class="round">{asked}</div>'

    demo = "<strong>Demo: this company and all its figures are invented.</strong> " if sheet["fictional"] else ""
    script = base64.b64encode(hashlib.sha256(JS.encode()).digest()).decode()
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'sha256-{script}'; base-uri 'none'; form-action 'none'">
<title>{esc(sheet['ticker'])} debate</title>
<style>{CSS}</style>
</head>
<body>
<header>
<h1>{esc(sheet['name'])}: {esc(headline)}</h1>
<p class="soft">Four AI analysts debated {esc(sheet['ticker'])} and an AI judge made the forecast. Data as of {esc(sheet['as_of'])}.{f' Time taken: {esc(took)}.' if took else ''}</p>
<p class="notice">{demo}This is not investment advice.</p>
{_odds(state, months)}
</header>
<main>
<h2>Why</h2>
<p>{_inline(v['reasoning'], known)}</p>
<p><strong>What would change the judge's mind:</strong> {_inline(v['would_change_my_mind'], known)}</p>
{priced}
{changed}
<h2>How the judge scored the speakers</h2>
{scores}
<h2>The debate</h2>
<p class="soft">Tap a number such as F1 to see the fact behind it.</p>
{rounds}
{asked}
<h2>Fact sheet</h2>
{_facts(sheet)}
<footer class="soft">Written by {esc(str(state['model']))}. Figures in the speeches were checked by code against the fact sheet; claims without a figure were not.</footer>
</main>
<div id="card" role="status" hidden></div>
<script>{JS}</script>
</body>
</html>
"""
