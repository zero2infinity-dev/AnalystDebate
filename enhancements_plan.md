# Enhancements plan

Ideas for making AI Analyst Debate Club more useful, in the order I would build them. Written 30 December 2026 from the code on `main`, plus trial fact sheets for AAPL and JPM built from Yahoo data only.

**Who this is for.** I assumed two kinds of user: the person who runs debates, and the people who read the published transcript. The app has no usage data or feedback to draw on, so the order is my judgement.

**Not listed.** Choosing the provider, model and key is already in [PR 1](https://github.com/zero2infinity-dev/AnalystDebate/pull/1), which is open.

**Size.** S is a small change to one file. M is a new command or module with tests. L touches several parts or adds something to maintain.

**Status, 30 December 2026.** All 11 are built, on the branch `claude/enhancements`, along with a budget you set before a debate starts. The README has the commands. The text below is the plan as first written, so it describes the app before the work.

Still to check with real accounts: a full debate against a live model, and reading filings from the SEC's site. Both were tested only against stand-ins.

What differs from the plan:

- **Item 5:** quotes are picked from the paragraphs with the most to say, not from named sections, so an unusual layout matters less.
- **Item 9:** the comparison forecast runs by default. `--no-baseline` turns it off, and `--judges 3` asks several judges.
- **Item 10:** one budget covers the whole list.

## Summary

| # | Enhancement | What the user gets | Size |
|---|---|---|---|
| 1 | Score past forecasts | Evidence of whether the verdicts are any good | M |
| 2 | Fix wrong or missing facts | Debates that don't argue from bad data | S |
| 3 | Save progress during a debate | A failed call no longer loses the whole run | S |
| 4 | Add upcoming events and estimates | Debates about what could move the stock next | S |
| 5 | Read the filings | Arguments based on what the company said | L |
| 6 | Compare with peers | "Expensive compared with what?" gets an answer | M |
| 7 | Make a shareable web page | A transcript people will want to read | M |
| 8 | Re-debate and show what changed | A reason to come back to a stock | M |
| 9 | Test whether the debate helps | Knowing if 17 calls beat one | M |
| 10 | Debate a watchlist | Several stocks in one command, ranked | M |
| 11 | Ask a follow-up question | Readers can challenge an analyst | M |

I would start with 1, 2 and 3. Forecasts can only be scored after at least three months, so the sooner debates are logged reliably, the sooner there is a track record.

## Build first

### 1. Score past forecasts

**Problem.** `verdicts.jsonl` records each forecast and the date to check it, but nothing ever checks it. The judge is told its forecasts will be checked.

**Proposal.** Add `python debate.py --score`. For each forecast that is due, it looks up both prices, records whether the stock beat SPY, and prints a track record:

- how often forecasts of about 60% came true, and the same for other levels
- the Brier score (average squared error), where always saying 50% scores 0.25 and lower is better
- results split by 3, 6 and 12 months, and by model

**Watch for**

- Fetch both the start and end prices again when scoring. The saved start price is adjusted for dividends only up to that day, so comparing it with a later price would miss dividends.
- A check date can fall on a weekend or holiday. Use the next trading day.
- Write results to a separate file, so the original log is never changed.
- Show the number of forecasts beside every figure. A handful proves nothing.

**Done when** a test log with known prices gives the right score, including one dividend and one weekend.

### 2. Fix wrong or missing facts

The fact checker treats the sheet as the truth, so an error there passes every check. I found these:

- **Banks get a false gross margin.** The JPM sheet says "Gross margin: 0.00%". Banks don't report one, so leave out ratios that don't apply to the sector.
- **`BRK.B` fails.** Yahoo returns no prices for it, while `BRK-B` works. Convert the dot to a dash.
- **Headlines are noisy.** Naming the company is enough to get in, so the AAPL sheet includes a story about moving shares into a Roth IRA. Filter for relevance, or let the user drop headlines before the debate.
- **Missing data is easy to overlook.** Warnings go to the terminal only. Put a "Not available" list on the sheet and in the transcript, so analysts and readers both see the gaps.

**Done when** each case above has a test.

### 3. Save progress during a debate

**Problem.** Files are written only after all 17 calls succeed. If the judge call fails, the 16 speeches already paid for are lost.

**Proposal.** Save `debate.json` after every round and add `--resume <run folder>`. On resume, replay the saved speeches through the fact checker first, because it remembers earlier sums.

**Done when** a run stopped after round 2 resumes and makes only the remaining 9 calls.

## Build next

### 4. Add upcoming events and estimates

**Problem.** The sheet looks backwards. It doesn't give the next earnings date, although a 3-month forecast will usually span one.

**Proposal.** Add the next earnings date, analyst earnings estimates and recent revisions, the last four earnings surprises, the average price target and net insider buying. The `yfinance` library already in use returned all of these for AAPL. Mark an earnings date as an estimate when Yahoo says it is one.

**Watch for** a longer sheet, which costs more and can bury what matters. Add these a few at a time.

### 5. Read the filings

**Problem.** The sheet lists filings by type and date only, a limit the README already notes. Analysts can see that a 10-Q exists but not what it says.

**Proposal.** Fetch the latest 10-K or 10-Q and the latest results release. Pull out short quoted passages on risks, outlook and results, and give each one a fact ID and a link. Check in code that every quote appears word for word in the filing.

**Watch for**

- Filings vary in layout, so finding the right section will sometimes fail. Say so on the sheet when it does.
- The number checker accepts any number found in a cited fact, so keep each passage short.

### 6. Compare with peers

**Problem.** The only comparison is SPY. AAPL's 37.9 times earnings means little without similar companies or its own history beside it.

**Proposal.** Add `--peers MSFT,GOOGL` to put valuation, growth and margins for a few peers on the sheet, and add the return of the matching sector fund.

**Watch for** automatic peer lists. Yahoo's industry list for Apple is led by Sonos and Turtle Beach, so let the user choose the peers.

### 7. Make a shareable web page

**Problem.** `transcript.md` is described as "the page to publish", but it is one long page of 16 speeches with bare fact IDs such as [F15].

**Proposal.** Also write a single `transcript.html` with:

- the verdict, the three probabilities and a short summary at the top
- fact IDs that show the figure and source when tapped or hovered over
- fact-check flags beside the sentence they refer to
- rounds that fold away, and a layout that works on a phone
- the "not investment advice" line kept near the verdict

**Watch for** headlines and model text, which must be escaped so they can't inject code into the page.

## Build later

### 8. Re-debate and show what changed

Add `--update` for a stock debated before. It would build a fresh sheet, list which facts moved, and show the old and new forecasts together. The judge already names one thing that would change its mind, so the update can report whether that happened.

### 9. Test whether the debate helps

For each stock, also ask the judge for a forecast from the fact sheet alone. That is one extra call. Once enough forecasts are due, item 1 shows whether the debate improves on it. Running the judge three times and showing the spread would also reveal how stable a verdict is. This needs item 1.

### 10. Debate a watchlist

Accept several tickers and finish with one table ranked by forecast. Show the expected cost and ask before starting, since every stock is another 17 calls. This needs item 3, so that one failure doesn't stop the batch.

### 11. Ask a follow-up question

Add `python debate.py --ask <run folder> "Bear, what about the debt?"`. The analyst answers from the same sheet, under the same rules and number checks. The answer is kept apart from the original debate and doesn't change the logged forecast.

## Not recommended for now

- **Testing on past dates.** The model may already know what happened to the stock, so the results would look better than they are. Forward scoring (item 1) is the honest test.
- **Buy and sell signals or automatic trading.** There is no track record yet, and it would raise legal questions about giving investment advice.
- **A hosted app with accounts.** It adds running costs, security work and Yahoo data-licensing questions. The web page in item 7 would show whether there is an audience first.

## Decisions made

1. **The person running debates comes first**, so the web page was built last.
2. **The user sets the budget** before each run.
