# AI Analyst Debate Club

Four Claude agents (bull, bear, quant, skeptic) argue one stock over four rounds. A fifth scores them and forecasts
whether the stock will beat SPY over 3, 6 and 12 months. Every number is checked against a fact sheet by plain code.

![The verdict page for an invented company: the chance of beating SPY over 3, 6 and 12 months, and why](docs/verdict.png)

![The opening round, with each figure linked to its fact and one unsupported figure flagged](docs/debate.png)

*The page a debate makes, shown with sample text about the invented company in `sheets/demo.json`.*

## Set up

Needs Python 3.10 or newer (`python3 --version`). From this folder:

    python3 -m venv .venv
    source .venv/bin/activate
    pip install -r requirements.txt

Then make your settings file and open it (`open -e` is for a Mac; any text editor will do):

    cp config.example.ini config.ini
    open -e config.ini

Fill in `key` and `sec_contact`. To use another provider, change `provider` and `model` too. Git ignores `config.ini`, so your key stays
on your computer.

What you fill in there wins over the terminal. Settings left empty can still come from `ANTHROPIC_API_KEY`, `SEC_CONTACT` or
`ant auth login` ([ant CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)). In a new terminal window, run
`source .venv/bin/activate` again before a debate.

## Run

    python debate.py sheets/demo.json     # invented company, no market data needed
    python debate.py AAPL --fetch-only    # just the fact sheet, to read or edit first
    python debate.py AAPL                 # the whole thing
    python -m pytest                      # no API calls

Each analyst also ends with the lowest and highest price they expect over the next 12 months: where they would buy and sell.
They are opinions, so code does not check them.

Each debate is up to 19 model calls: one to pick quotes from filings, 16 speeches, the judge, and one forecast made from the
fact sheet alone, to compare with. An analyst who leaves their prices out is asked once more. `--no-baseline` skips that last one. `--judges 3` asks three judges, averages their forecasts and shows how far apart they were.

The time taken is shown at the end, with or without a verdict, and saved with the run. It covers fetching the data and the debate, added up over every `--resume`,
without the gaps in between.

## Debate a watchlist

    python debate.py AAPL,MSFT,NVDA --budget 5

The stocks are debated one after another. Spaces work as well as commas. The budget covers the whole list. If one stock fails, the others still run. The list ends with a table ranked by the 12-month
forecast, saved as `runs/watchlist-<time>.md`, with the `--resume` command for anything unfinished.

## Come back to a stock

    python debate.py AAPL --update             # a new debate, plus what changed since the last one
    python debate.py --ask <run folder> "Bear, what about the debt?"

An update shows which facts moved, the old and new forecasts, and whether the thing that would have changed the judge's mind has
happened. The new judge isn't shown the old forecast, so that it can't lean on it.

A question goes to the analyst you name, under the same rules and number checks. It is one model call, and the answer is added to
the end of the transcript. The verdict and the logged forecast stay as they were.

## See every run on one page

    python summary.py --open

This makes `runs/summary.html` from every debate in `runs/`: a table you can sort, the judges' reasons, and what is still unfinished,
with a link to each debate. Run it again after new debates. If you have used `--score`, it also shows what happened.

## Check the track record

    python debate.py --score              # no model calls

Run this now and then. It looks up every forecast that has come due, with dividends counted, and prints how often the
forecasts came true, by model and period, and whether the debate beat the fact sheet alone. It also saves the page as
`track-record.md`. The first forecasts come due three months after your first debate.

## Set a budget

Every run has a spending limit: `--budget` if you give it, else `budget` in `config.ini`, else $1. The expected cost and the limit are
shown before the debate starts.

    python debate.py AAPL --budget 2      # stop before spending more than $2
    python debate.py AAPL --budget none   # no limit

- If the budget runs out, the debate stops and what was finished is kept. Carry on with `python debate.py --resume <run folder>`;
  `--budget` then covers only what is still to be spent.
- `--resume` also works after a crash, a lost connection or Ctrl-C. Finished speeches are never paid for twice.
- With Claude, each answer's length is capped so that the run stays inside the budget. NVIDIA's are capped too. Other providers
  differ on such limits, so there the budget is checked before each call, and calls already under way can go over it.
- Prices are known for the current Claude Opus, Sonnet and Fable models. For any other model, set `price_input` and
  `price_output` in `config.ini`, in dollars per million tokens. The cost shown is worked out from these, so your bill is the final word.

## Choose what goes on the sheet

    python debate.py AAPL --peers MSFT,GOOGL   # compare with up to four companies you choose
    python debate.py AAPL --drop F27,F31       # leave out facts, such as headlines that don't matter
    python debate.py AAPL --no-filings         # skip the quotes from filings

Besides prices, ratios and accounts, the sheet has the next results date, analysts' forecasts and how they have changed, recent
earnings surprises, insider dealing, and the return of the fund that tracks the company's sector.

It also quotes the latest 10-K or 10-Q and the latest results release. The model picks the passages, which is one more call, and
code checks that each one is in the filing word for word and widens it to whole sentences. Each quote links to its filing.

The sheet ends with a list of what could not be found, so that the analysts and the readers both see the gaps.

## Use another model

In `config.ini`, set `provider`, `model` and `key`:

| provider | |
|---|---|
| `claude` | the default; `model` can be left empty |
| `openai`, `openrouter`, `gemini`, `nvidia` | need `model` and `key` |
| `ollama` | runs on your computer; needs `model`, no key |
| any other name | also needs `base_url`, the address of an OpenAI-style chat completions API, such as `https://api.example.com/v1` |

NVIDIA's model IDs are on [build.nvidia.com](https://build.nvidia.com) and include the maker's name, as in `maker/model`.

To set a budget with a model that isn't Claude, fill in `price_input` and `price_output` as well. A different Claude model must accept
the effort setting.

Without a `config.ini`, the same settings can come from the terminal: `DEBATE_BASE_URL`, `DEBATE_MODEL` and `DEBATE_API_KEY`.

All five agents use the same model, and each verdict is logged with its name. Compare track records per model.

## What you get

- `runs/<ticker>-<time>/transcript.html`: the page to publish. One file that needs nothing else, works on a phone, and shows the fact
  behind each ID when you tap it. Fact-check flags sit beside the sentence they are about.
- `transcript.md` beside it is the same debate as Markdown, and `debate.json` has everything as data.
- `verdicts.jsonl`: one line per real debate, with both starting prices, the forecasts and the dates to check them. Keep this file safe.
- `results.jsonl`: what happened, one line per scored forecast.

## Where to change things

- `config.ini`: provider, model, key, prices and SEC contact. `config.py` reads it.
- `prompts.py`: the characters, house rules, rounds, judge and follow-up questions.
- `factsheet.py`: what goes on the sheet.
- `filings.py`: what is read from filings, and how quotes are picked and checked.
- `prices.py`: the price ranges.
- `factcheck.py`: number checks. Flags: `UNSUPPORTED`, `MISCITED`, `UNCITED`, `BAD_CALC`, `UNKNOWN_FACT`. It reads sums in many forms, with or without `= result` or `billion`.
- `debate.py`: the commands, the running order, the transcript, saving and resuming.
- `score.py`: scoring past forecasts.
- `page.py`: the web page of one debate. `summary.py`: the page of all of them.
- `models.py`: the providers, prices and budget.

## Limits

- The checker reads numbers only. It cannot tell "rose" from "fell", or spot a false claim with no figure in it; the judge is told to.
- Only the most telling paragraphs of two filings are read, about 30,000 characters of each. Tables are skipped. Other filings are listed by type and date.
- US-dollar listings only. Banks and foreign filers may have gaps in the SEC accounts.
- Yahoo sometimes refuses requests. The sheet is then built from what is left, with a warning.
- The default model is Claude Opus 5.6, which needs 30-day data retention on your API account.

## How LLM sessions and context work

There are no ongoing LLM sessions. Every call starts fresh, and the app sends it everything it needs from the run's saved file, `debate.json`.

**Across rounds**
- **Analysts** get the fact sheet, which includes quotes from company filings, plus their role and every speech from earlier rounds. The four in a round don't see each other's answers until the next round.
- **The judge** gets the fact sheet, all 16 speeches, the price ranges and the fact-check flags. The analysts never see the flags.
- **The comparison forecast** gets only the fact sheet.

**Across tickers**

Nothing carries over except the shared budget. Each stock has its own fact sheet and speeches.

**Picking up a saved debate**
- `--resume` reloads the saved speeches and makes only the missing calls, on the same model.
- `--update` starts a new debate on fresh data. The judge is told what the last judge said would change its mind, but not the old forecast.
- `--ask` sends one analyst the whole debate and any earlier questions, but not the verdict.

**Context size**

Speeches are never trimmed. In the first 16 real debates, the largest judge call was roughly 13,000 to 21,000 tokens. NVIDIA lists
[up to 1M](https://build.nvidia.com/nvidia/nemotron-3-ultra-550b-a55b/modelcard) for Nemotron 3 Ultra, but gives no figure we could find for its hosted service.

## License

[MIT](LICENSE)
