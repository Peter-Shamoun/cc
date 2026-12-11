# ClaimClarity: what was fixed

Date: 2026-12-11. Base: the `dna.app.claimclarity` working tree as received (commit `b4d2c51` on branch
`claude/sleepy-tesla-46j210` of `peter-shamoun/cc`). Source of the problems: `claimclarity_struggles.md`.

## How far each fix is backed

- **Replayed**: the real product code was run on a synthetic lake (4.1M claim payments, 13.8M adjustments, 71 payment
  months, unnormalised payer names), once on the base and once on the revised tree. A replay shows what the model is
  given and what is rejected. It does not show what Haiku then writes.
- **Unit-tested**: covered by tests in the suite, not replayed on data.
- **Prompt only**: wording changes. Not tested; argued from reading the prompts.

Nothing was run against a real lake or against Bedrock, and no latency was measured.

## Fixes for the documented struggles

| # | Struggle | Cause found in the code | Fix | Backed by |
|---|---|---|---|---|
| 1 | The model misreads the result (wrong "largest", counts written as dollars) | `answer` gave the model the first 20 rows as positional arrays while the user's table showed 50; `gold_context.md` forbade `ORDER BY`, so the rows were unsorted | `answer` returns the same 50 rows the user sees as named records, plus the highest, lowest and sum of every numeric column over all rows and which column the result is sorted by. `say` is rejected when a number, a `$` on a count, or a "largest/highest" claim does not match the result (two rejections at most, then accepted). Breakdowns are ordered by their measure. | Replayed |
| 2 | False statements about the table ("lists each payer" with 50 of 67 rows) | Nothing told the model which rows the table shows | `answer` reports the rows shown, the first and last row, and whether a CSV is attached. `say` rejects "full list" wording on a truncated table. | Replayed |
| 3 | Wording does not match the SQL (wrong denominator named) | The result held only the rate | A rate, share or percentage column is rejected unless its numerator and denominator are columns beside it | Replayed |
| 4 | Claims with no query behind them (code meanings from memory) | CARC, RARC and procedure descriptions ship in the repo but were never exposed to queries | Every session has `gold.carc_code`, `gold.rarc_code` and `gold.procedure_code`; the prompt requires code meanings and "almost all"-type statements to come from a query | Replayed (tables); prompt only (rule) |
| 5 | "How many payers" gives different numbers | Five payer identifiers and no definition of "a payer" | One definition: distinct `n1_pr_payer_name` in `gold.payment_835`, stated as names as written | Prompt only |
| 6 | The 25 largest short-paid claims were never delivered | "Expected" was undefined, so the model built a per-claim aggregation over all history | Computable definition (paid plus patient responsibility below the payer's allowed amount, latest three months by default) and a worked example query | Prompt only; the example query was not run on data |
| 7 | A chart of two measures plots one | One `--chart`, one y measure | `--chart` takes one chart or a list of two; the API emits one chart part per measure. No contract change. | Replayed |
| 8 | "What would you appeal first" ranks by dollars only | No rule for appealability | Denial categories mapped to a next step (`NEXT_STEP_OF_DENIAL_CATEGORY`) and a ranking rule in the business definitions | Prompt only, one test |
| 9 | The query service died; queries hit "out of memory (2.7 GiB)" | Each session is its own DuckDB instance with its own 3 GB limit; nothing restarted a dead service | Open sessions are capped (default 2) and share one memory budget (default 4,096 MB); the opener waits up to 30 s when busy; the API restarts a dead service once and retries | Unit-tested with fakes |
| 10 | A mixed-case payer name returns 0 rows silently | The schema prompt said "compare names exactly as given"; nothing checked a name literal | A payer-name literal that matches no stored value fails before the query runs and lists the stored spellings by volume | Replayed |
| 11 | Clarification pauses on vague questions | No default reading for vague words; a must-ask example in both prompts | Default readings in the business definitions; the example replaced | Prompt only |
| 12 | Turns take 22-70 s, worst 222 s | Repeated full scans after a timeout; results remembered only inside one question; the model did not know table sizes | Result cache per customer and gold version; a full scan of a table that already timed out is rejected at once; `coverage` gives row counts; prompt rule to send a known query straight to `answer` | Replayed (fail-fast, cache) |
| 13 | 13-16 s before the first SQL | The clarify gate ran before the analyzer started; `coverage` cost a model round trip; effort fixed at high | The gate runs beside the analyzer; the coverage line is in the first message; effort is read from `CLAIMCLARITY_ANALYZER_EFFORT` (default high) | No dedicated test for the gate change |
| 14 | `say` and `coverage` steps never seen in the UI | `api/live.py` had no handling for `say`, `coverage`, `reply` | A greeting no longer shows "Exploring the schema"; `coverage` has its own label and carries its text; `say` is no longer stored as a refusal | Replayed; not viewed in a browser |
| 15 | `api/tests` cannot be collected | `conftest.py` imported a `demo` package that is not in the tree | A scripted model and a local-snapshot app fixture in `api/tests`; 262 tests now run, 22 demo-only files are skipped | Runs |
| 16 | Single runs, Haiku testers | Process gap | No code fix; the replay harness is the answer to it | - |

## Problems found beyond the document, and fixed

| Problem | Fix | Backed by |
|---|---|---|
| The prior-result gate answered follow-ups from a table holding only its first 50 rows ("Is paid below billed every month?" from 50 of 71 months) | The gate only uses tables that hold all their rows | Replayed |
| Decimal counts and units shown as dollars in tables; EDI prefixes left in column labels | Count and unit names are typed as numbers; more prefixes are stripped | Unit-tested |
| A trend ordered by date ascending hid its latest months behind the 50-row table | `answer` rejects it and asks for date descending or fewer rows | Replayed |
| A timed-out query took 1.0-1.6 s to return on a 0.4 s limit, all charged to the question's budget | The error returns at the limit; the cancelled statement unwinds in the background with its connection out of the pool | Replayed on local DuckDB only |
| `IN ('Aetna', 'Cigna', 'Humana')` returned Aetna and silently dropped the other two | Covered by fix 10 | Replayed |

## Decisions made that need confirming

- **Short-paid** means paid plus patient responsibility below the payer's allowed amount, over the latest three full
  months unless a period is named. The data holds no contract rates.
- **Default readings** for vague questions (largest payer = by paid amount; "how are we doing" = the latest 12 months
  of billed, paid, claim payments and denial rate; and so on) in `analyzer/prompts/shared/business_definitions.md`.
- **Per-session memory** is now about 2 GB by default instead of 3 GB. Change it with
  `CLAIMCLARITY_QUERY_SERVICE_MEMORY_BUDGET_MEGABYTES` and `CLAIMCLARITY_QUERY_SERVICE_MAXIMUM_OPEN_SESSIONS`.

## Read before relying on it

- `api/strands_analyzer.py`: the parallel clarify gate restructures the turn's control flow and has no dedicated test.
- The `say` check can reject a correct answer; the cost is at most two extra model round trips.
- The result cache assumes gold data never changes within a version.
- The timeout change was not run through the query service, where cancellation goes through the `quack` extension.

## Tests

| Suite | Base | Revised |
|---|---|---|
| `analyzer` + `claimclarity_lake` | 74 pass (analyzer) | 142 pass, 1 fails |
| `api/tests` | cannot be collected | 262 pass, 22 skipped, 1 collection error |

The one failure and the one error also occur on the base: `claimclarity_lake/test_real_lake.py` expects `gold/` where
the code builds `gold_refactor/`, and `api/tests/test_deploy_doc.py` needs `docs/frontend/deploy.md`, which was not in
the tree.

## Not done

- No fix was checked with the real model, the real lake or the web UI in a browser.
- Not replayed: the short-paid example query, the session cap and restart, the prompt-only fixes.
- No tests for the busy-wait in `analyzer/opener.py` or for the parallel gate.
- Left as found: the top-level `tests/` directory fails at collection on missing modules (`claimclarity_sim` and
  others); `SnapshotOpener` loads `httpfs` even for a local snapshot; `api/tests/test_patterns_119.py` imports
  `api.transcripts`, which does not exist.

## Where things are

- Revised tree: `dna.app.claimclarity/` (this zip). Diff against the base: `git diff b4d2c51 -- dna.app.claimclarity`.
- Replay harness, cases and outputs: `claimclarity_eval/` in the same branch (`make_lake.py` rebuilds the lake in about
  three minutes; `cases/` and `out/` hold each case's base and revised output).
