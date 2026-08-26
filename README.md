# psxwatch

News → company impact scoring → scenario analysis for the Pakistan Stock Exchange.

```
sources.py   50 feeds across 3 tiers (primary / financial press / general+intl)
ingest.py    fetch → dedupe → regex entity prematch → SQLite
analyze.py   Haiku triage → Sonnet structured impact scoring
scenario.py  counterfactual analysis + adversarial red-team pass
universe.py  company profiles and alias/matching rules
```

## Setup

```bash
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...

python -m psxwatch.ingest      # pull and store
python -m psxwatch.analyze     # score
python -m psxwatch.scenario "Strait of Hormuz fully reopens"
```

## Why it's built this way

**Deduplication before scoring.** Pakistani outlets syndicate heavily — one APP
or Reuters story arrives from eight mastheads. Score them all and you have built
a syndication-volume detector wearing a sentiment detector's clothes. `dedupe()`
collapses near-identical copy by shingled Jaccard similarity and keeps the
most-primary source as canonical.

**Two-stage model routing.** Triage with Haiku 4.5 kills ~70% of volume cheaply;
only survivors reach Sonnet 5. Roughly a 10x cost reduction versus scoring
everything with the larger model.

**Evidence-or-nothing prompting.** Every score must quote the article span that
justifies it. No quotable span → the model must return neutral. This is the
primary defence against fluent invention.

**`priced_in` scored separately from `direction`.** The single most common failure
of naive news-sentiment systems is treating known-positive news as actionable.
It isn't. The market read the same headline.

**Mechanism required.** The model must name a P&L or balance-sheet line — gross
refining margin, inventory gain, receivable days, throughput. "Positive
sentiment" is unfalsifiable; "compresses working capital tied up in import LCs"
can be checked against the next quarterly.

**Red-team pass on scenarios.** An LLM will always generate a plausible winner
list. The second call exists only to attack the first. Conclusions that survive
are worth something; conclusions that don't were always narrative.

## Cost estimate

~800 articles/day, after dedupe ~300 unique, after triage ~90 scored:

| stage | model | approx daily |
|---|---|---|
| triage | Haiku 4.5 | $0.10–0.20 |
| scoring | Sonnet 5 | $1.50–3.00 |
| scenarios | Sonnet 5 | $0.10 each |

Under $100/month. Use the Batch API for the scoring stage if you don't need
same-hour latency — roughly half price.

## Things you must fix before trusting this

1. **Verify every feed URL.** They were written from knowledge of these
   publishers, not tested against live endpoints — Pakistani news sites change
   and drop RSS paths often. Run ingest, read the `!` error lines, and repair.
   Expect 30–40% to need correction on first run.

2. **PSX company announcements are scraped, not RSS.** The `kind: "scrape"`
   entries in `sources.py` are stubs. Company filings on dps.psx.com.pk are the
   highest-value stream in the whole system and the only one that is genuinely
   primary. Build that scraper first if you build nothing else.

3. **Expand the universe.** 17 companies here. Cover the KSE-100 properly, and be
   careful with alias collisions — the `strict` flag exists because tickers like
   POL and GO match ordinary text constantly.

4. **Backtest before believing.** Store scores with timestamps, wait 90 days,
   then check whether `magnitude>=2, priced_in=unlikely` calls actually preceded
   abnormal returns. My honest expectation: weak-to-no predictive power on
   direction, genuine value as a *filter* that surfaces things you'd have missed.
   Build it for coverage, not for alpha.

5. **The hard part is not the LLM.** It's the feed plumbing, the dedupe
   thresholds, and the alias table. Budget your time accordingly.

## Known limits

- Urdu-language sources aren't handled; some policy detail breaks there first.
- PSX has thin liquidity in mid-caps — a signal you can't fill isn't a signal.
- Circular debt dominates several of these names more than any news flow does.
- Nothing here is investment advice, and none of it has been backtested.

---

# Part 2 — Filings analysis

```
announcements.py  scrape PSX announcements, classify, download filing PDFs
schema.py         line-item schema + arithmetic validation
extract.py        LLM transcribes PDF -> line items, retries on failed validation
ratios.py         DETERMINISTIC ratio engine — no LLM
report.py         expectations baseline + narrative note
test_agp.py       golden-reference regression test (53 assertions)
```

```bash
python -m psxwatch.announcements          # scrape + download filings
python -m psxwatch.extract AGP            # PDF -> validated JSON
python -m psxwatch.report extracted/AGP_*.json
python -m psxwatch.test_agp               # must stay 53/53
```

## The one decision that matters

**The LLM never does arithmetic.** It transcribes line items in; it interprets a
finished table out. Every ratio between those two points is Python.

Models are unreliable at multi-step arithmetic and — the actual problem — they
are *fluent* about it. A model that computes DIO as 176 days when the answer is
158 presents 176 with identical confidence. There is no tell in the output. The
only defence is to not ask.

`test_agp.py` proves the engine reproduces a published analyst breakdown of AGP's
H1 FY26 across 53 metrics — growth, margins, cost structure, DIO/DSO/DPO/CCC,
liquidity, leverage, cash-flow quality, and valuation. If a change breaks one
assertion, the change is wrong.

## Extraction integrity

`schema.validate()` checks the transcription against the statement's own
arithmetic: gross profit = revenue − COGS, net income = PBT − tax, assets =
liabilities + equity, plus containment and column-duplication checks. Real
statements always foot, so a failure means a misread row, column, or units
multiplier.

On failure, `extract.py` re-prompts with the *specific* broken identity. This is
much more effective than a generic retry — the model is told exactly which
number can't be right.

The most dangerous single error is units. Pakistani statements are usually in
PKR '000, occasionally in millions. Getting it wrong is a silent 1000x error that
every ratio inherits. The extraction prompt makes this rule #2 and requires the
model to record the conversion it applied.

## On "was it up to expectations"

**Read this before trusting any beat/miss language.**

Pakistan has no free machine-readable sell-side consensus. Real estimates live in
AKD, Topline, Arif Habib, JS and Insight notes, or on Bloomberg/Refinitiv. Paid,
mostly not redistributable.

So this system cannot honestly say "beat consensus by 4%". Anything that claims
to is inventing the estimate. Instead it names its baseline explicitly:

| basis | quality | may say "consensus"? |
|---|---|---|
| `broker` — estimates you entered into the `estimates` table | high | yes |
| `trend` — regression on 4-8 prior comparable periods | medium | no |
| `seasonal` — prior-year period adjusted by trailing growth | medium | no |
| `naive` — prior-year period, unadjusted | low | no |

The report prompt hard-blocks the words "consensus", "beat" and "missed" unless
basis is `broker`. With any other basis it must say "versus our extrapolated
baseline" and state that no consensus was available.

To get real consensus: enter broker estimates manually into `estimates` ahead of
results. Tedious, but it is the difference between analysis and fabrication.
Backfill `history` from prior filings to enable the trend baseline.

## Remaining work

1. **The scraper selectors are unverified.** dps.psx.com.pk renders much of the
   announcements table client-side. If `fetch_listing` returns nothing, open the
   page in a browser, watch the Network tab, and use the underlying XHR/JSON
   endpoint. Do not fight the HTML.
2. **Banks and insurers need a different schema.** No gross profit, no inventory,
   no CCC. They need NIM, CASA, cost-to-income, CAR, NPL ratio, coverage. The
   current schema will produce nonsense for HBL, MCB, UBL, MEBL.
3. **Consolidated vs unconsolidated** must stay consistent across periods or
   growth rates are meaningless.
4. **Backfill `history`** — the trend baseline needs 4+ prior periods per company.
5. **One-offs.** Asset revaluations, insurance claims and FX swings distort a
   single print. A note that treats a one-off as run-rate is worse than no note.

---

# Part 3 — Context and forensics

```
forensics.py       Sloan / Beneish / Altman Z"-EM / Piotroski — deterministic
context.py         own-history percentiles + sector peer comparison
test_forensics.py  49 assertions (formula + suppression behaviour)
run_tests.sh       full suite; must pass before publishing any note
```

## Why context was the priority

`ratios.py` gave correct numbers with no meaning. "AGP's DIO is 176 days" is
trivia. "176 days — outside its entire recorded range, versus a 132-day own
median and a 134-day peer median" is a finding. Identical arithmetic, completely
different information content.

`context.py` runs two independent comparisons that answer different questions:

- **Time series** (own history) — is this a break in trend?
- **Cross section** (sector peers, same period) — is this company-specific, or is
  the whole industry doing it?

You need both. A metric that is bad versus history but matches every peer is a
sector story. Treating that as a company failing is one of the most common
analytical errors in equity research, and the report prompt now hard-requires the
distinction.

## Forensic composites

| model | what it catches | AGP H1 FY26 |
|---|---|---|
| Sloan accrual ratio | earnings not backed by cash | **0.172 — POOR** |
| Piotroski F-score | 9-point fundamental quality | **3/9 — WEAK** |
| Beneish M-score | manipulation-like accounting profile | suppressed (no PPE/dep in interim) |
| Altman Z"-EM | distress risk | suppressed (no retained earnings) |

Two of four suppressed is the system working correctly, not failing. Condensed
interims genuinely omit these inputs, and a suppressed score is honest where a
fabricated one is dangerous.

### Design rules in `forensics.py`

- **Missing inputs suppress the score.** They never default to zero. A zero in a
  Beneish component drags M toward a false "clean" reading.
- **Zero is not the same as absent.** Operating cash flow can legitimately be
  zero; total assets cannot. `_absent()` applies per-field policy. This was a
  real bug caught by the test suite — `if not value` silently treated a
  break-even OCF as missing data.
- **Retained earnings is deliberately not zero-permitted.** Accumulated losses
  make it legitimately negative, but exactly zero means unread — and allowing it
  would set Altman's X2 to 0 and manufacture a false distress signal.
- **Sector exclusions.** Altman and Piotroski are undefined for banks, insurers,
  modarabas and leasing companies. They suppress rather than emit nonsense.
- **All four were calibrated on annual US data.** Applying them to six-month
  Pakistani interims is a real stretch, so every result carries a `reliability`
  field and interim scores are labelled indicative.

**These are screens, not verdicts.** A flagged Beneish score means the accounting
profile resembles manipulators in Beneish's sample. It is not evidence of fraud;
false-positive rates are substantial. Treat it as a prompt to read the notes.

## Test discipline

```bash
./run_tests.sh    # 53 ratio assertions + 49 forensic assertions
```

Formula tests use synthetic inputs where the answer is hand-computable, verifying
arithmetic rather than real-world validity. Behaviour tests verify that missing
inputs suppress rather than silently zero — the property most likely to regress
during refactoring, and the one keeping the system honest.

## Next increments, in order

1. **Backfill `ratio_history`** — 8–12 periods per company. Everything above is
   already built; it is inert until the history table has data. Highest value per
   hour remaining.
2. **Notes-to-the-accounts extraction** — debt maturity schedule, related-party
   transactions, contingencies, segment splits, inventory provisioning. The face
   of an interim is 4 pages; the notes are 20+ and that is where information
   lives.
3. **Restatement detection** — diff this filing's prior-year comparative against
   what last year's filing actually reported. Silent restatements invalidate
   every YoY growth figure. Needs history first.
4. **Banking schema** — NIM, CASA, cost-to-income, CAR, NPL, coverage. The
   current schema produces nonsense for HBL, MCB, UBL, MEBL.
5. **SQL tool for the report model** — let it query history and peers itself
   instead of receiving a static dump. Turns a summariser into an analyst.

---

# Part 4 — Driver-exposure model

```
drivers.py        registry of external variables + staleness-enforced store
exposure.py       company exposure matrix, transmission engine, event templates
test_exposure.py  33 structural assertions
```

## The idea

Not "cement news → cement sentiment". Instead a quantified chain:

> North dispatches −12.3% (APCMA, Jul-26) → MLCF has 95% North revenue exposure →
> Rs9,348mn of annualised revenue affected → 35% cement contribution margin →
> **estimated EBIT impact −Rs3,272mn, −21.8% of EBIT, confidence 0.31**

Every step is a number with a source. A driver is never a sentiment: "cement
demand is weak" is not a driver; "North zone local dispatches, July 2026,
2.41mn tons, −12.3% YoY, APCMA" is.

## Four rules that keep it honest

**1. Pass-through determines the SIGN, not just the size.**
Diesel +10% is not "bad for everyone":

| | mechanism | sign |
|---|---|---|
| Cement | absorbs freight until bag prices rise | **negative** |
| OMC (PSO) | regulated per-litre margin; price change creates inventory gains | **positive** |
| Regulated utility | fuel passed through by formula | ~neutral |

Same driver, same direction, opposite signs. Any model mapping "diesel up = bad"
is wrong more often than right. Tested explicitly.

**2. Volume shocks flow at contribution margin, not net margin.** Using net
margin is the most common error in this kind of analysis and understates cyclical
operating leverage badly.

**3. Stale drivers suppress rather than extrapolate.** Estimating July's cement
impact from January's dispatch figure is worse than saying nothing. Every driver
has a `stale_after_days`; past it, `latest()` returns None.

**4. Binary policy exposures refuse to invent a magnitude.** A refinery policy
moving from ECC approval to cabinet ratification is real exposure with no
estimable earnings number. The engine flags direction and explicitly declines to
produce rupees — Pakistani policy frequently stalls between stage 2 (ECC
approved) and stage 4 (agreements signed), which is exactly where sentiment runs
ahead of earnings.

## Event templates

Real events are never one driver. `major_flood` expands into six simultaneous
shocks — rural income, fertiliser offtake, cotton, tractors, construction — with
different signs and lags. Output on the test book:

```
MLCF   -37.7% of EBIT  channels=2
MTL    -35.0% of EBIT  channels=1
EFERT  -25.0% of EBIT  channels=1
```

Templates carry structural notes for what the model does NOT capture — e.g.
cement demand **reverses to a tailwind** 2–4 quarters after floods as
reconstruction begins.

### A finding the tests surfaced

Hormuz disruption vs normalisation: ATRL, MLCF, DGKC and LUCK invert cleanly.
**PSO does not** — it reads negative in *both* directions. The disruption
template includes PKR devaluation; normalisation omits it, because currencies do
not snap back when a shipping lane reopens. PSO's FX loss on import payables
(−Rs26.3bn) swamps its inventory gain (+Rs3.6bn).

My first version of that test asserted universal sign inversion and failed. The
code was right and the test was naive — a symmetry assumption would have hidden a
real asymmetry.

## The bottleneck is data, not code

**The seeded exposures are PRIORS, not measurements.** Every one carries
confidence ≤ 0.6, `source` beginning "PRIOR", and a caveat in the output saying
so. Confidence is further multiplied by 0.7 for any prior-based exposure.

To make this genuinely useful:

1. **Verify exposures against annual report segment notes.** Revenue by region
   and cost-of-sales breakdowns are disclosed. Replace each prior with a sourced,
   dated figure. This is manual and it is the highest-value work remaining.
2. **Build driver feeds** — APCMA monthly dispatches, OGRA fortnightly prices,
   NFDC offtake, PAMA sales, NDMA flood bulletins. None have clean APIs.
3. **Replace priors with regressions.** `estimate_elasticity()` fits stored
   company history against driver history, but needs ≥8 paired observations and
   returns None below that. A two-point regression is worse than an honest prior.
   Its own caveat notes it is simple OLS with no lag selection or controls — an
   order-of-magnitude sanity check, not a measurement.
4. **Contribution margins are sector assumptions**, not company measurements.
   Derive them per company from the cost structure once history exists.

## Where the LLM belongs in this layer

Reading driver values out of unstructured reports ("APCMA data showed North zone
dispatches of 2.41mn tons, down 12.3%") into `Observation` records. That is
transcription, which models do well.

It does **not** supply coefficients, compute impacts, or decide signs. Same rule
as `ratios.py`: extraction and interpretation at the edges, arithmetic in the
middle, in code that can be tested.

---

# Part 5 — News bridge and cross-sector coverage

```
bridge.py         news article -> validated driver observations (the missing link)
test_sectors.py   31 assertions on cross-sector sign divergence
```

## The bridge was the actual gap

Parts 1 and 4 were two systems that never spoke. `analyze.py` scored news
sentiment; `exposure.py` modelled driver impacts; nothing connected them.
Sentiment scoring alone answers "is this positive for cement?" — the exact
question the driver-exposure design exists to replace.

`bridge.py` closes it:

```
"APCMA data showed North zone dispatches of 2.41mn tons, down 12.3%"
        |  LLM — transcription only
        v
Observation(cement_dispatch_north, 2026-07-31, 2.41, yoy=-0.123, APCMA)
        |  code — deterministic, unit-tested
        v
MLCF -21.8% of EBIT | DGKC -18.5% | LUCK -9.7%
```

The model never names a company, never assigns a direction, never estimates an
impact. It reads numbers out of prose. **An article with no quantities yields no
observations** — the common and correct outcome, since most business journalism
contains no extractable figure.

### Validation rejects what would poison the engine

Tested rejections: units errors (2,410,000 "mn tons"), percentages entered as
fractions (`yoy_change=12.3`), hallucinated driver IDs, malformed dates, unit
mismatches, and sub-0.4 confidence. Each would otherwise silently corrupt every
downstream impact.

The policy ladder is spelled out in the prompt because reporting blurs it
constantly: *"approved by ECC subject to cabinet ratification"* is **stage 2, not
stage 3**, and that gap is where Pakistani policy most often stalls.

## Coverage: 50 drivers, 90 exposures, 37 companies

Added dairy, pharmaceuticals, textile, tech, autos, steel and fertiliser.

## A sector is not a bloc

The dairy case is the sharpest illustration on the exchange, and it emerged from
checking the names rather than assuming them:

| company | model | position | raw milk price falls |
|---|---|---|---|
| **FFL** (Fauji Foods) | B2C processor | **buys** raw milk | **positive** — margin relief |
| **PREMA** (At-Tahur) | integrated B2C | **owns** its herd | **unaffected** — cost is feed |
| **GDL** (Ghani Dairies) | B2B dairy farm | **sells** raw milk | **negative** — revenue line |

**GDL is FFL's supplier, not FFL's peer.** Its customers are Nestlé Pakistan, IRC
Dairy and Fauji Foods. Any system bucketing these three as "dairy" gets the sign
wrong on at least one.

On a packaged-demand decline all three fall, but by different routes — and GDL's
hit is **lagged and lower-confidence** because it arrives second-hand through its
customers' procurement:

```
FFL     -24.5% of EBIT  lag=0m  conf=0.28
PREMA   -12.3% of EBIT  lag=0m  conf=0.28
GDL      -6.6% of EBIT  lag=1m  conf=0.196
```

A counter-intuitive one that the model gets right: **a rising loose-milk price is
a tailwind for packaged processors.** Loose milk is the substitute; when it gets
dearer the price gap narrows and consumers trade *up* into packaged.

### The same structure recurs everywhere

**PKR devaluation has no market-wide sign:**

```
SYS   +1,536mn   dollar revenue, rupee costs
NML     +880mn   textile exporter
INDU  -4,920mn   imported CKD kits
PSO  -87,720mn   unhedged USD import payables
```

**Pharma margin is set by regulation, not demand.** AGP: a DRAP revision of +10%
is worth +14.0% of EBIT; API cost inflation of +15% costs −14.7%. Pass-through is
deliberately low (0.25) because selling prices are capped — which is precisely
why pharma margins compress when the rupee weakens.

**Contribution margin varies by business model, not sector label.** Dairy
farming (0.35), integrated (0.30) and processing (0.22) are separate entries.

### On GDL specifically

Ghani Dairies filed for a Main Board IPO by book building at a PKR 24 floor.
**Verify its listing status and final ticker before relying on these exposures** —
they are inert until it trades. Note also that GDL and PREMA both recognise IAS 41
fair value gains on livestock and on milk at the point of milking. That is
**non-cash income flowing through the P&L**, so expect OCF/NI divergence — exactly
what `forensics.sloan_accruals()` is built to catch. Read those two names'
earnings quality with that in mind.

## Test suite

```bash
./run_tests.sh   # 53 ratios + 49 forensics + 33 exposure + 31 sectors = 166
```

## Still outstanding

1. **Every exposure remains a PRIOR.** Confidence ≤ 0.6, multiplied by 0.7 again,
   disclosed in each output caveat. Verifying them against annual report segment
   notes is the highest-value remaining work and it is manual.
2. **Driver feeds are not built.** APCMA, OGRA, NFDC, PAMA, NDMA — no clean APIs.
   The bridge handles articles about them; direct feeds would be better.
3. **Correlated drivers double-count.** `api_price_index` and `pkr_usd` move
   together for pharma; summing both channels overstates. Event templates avoid
   pairing them, but ad-hoc multi-driver queries can still double-count.
4. **Banks remain unmodelled** — different schema and different drivers entirely.

---

# Part 6 — Grounded verification

```
verify.py       annual report -> segment tables -> derived exposures -> reconciliation
test_verify.py  29 assertions
```

## "Can't the LLMs just talk to each other?"

Partly, and the split matters more than the answer.

**Automatable:** reading a segment revenue table out of an annual report into
structured numbers. Transcription. Models are good at it, and it is most of the
manual labour.

**Not automatable by debate:** establishing what MLCF's North/South split
actually *is*. Two models discussing that without the document in front of them
will agree — and their agreement is not evidence. They share training data, so
they share priors, so consensus is **correlated error wearing the costume of
verification**. That is worse than no check, because it manufactures confidence.

The rule: **agents get sources, not opinions.**

```
Extractor   reads the PDF, emits segment tables WITH page numbers and quotes
Challenger  re-reads THE SAME PDF and attacks the extraction
Code        computes the exposure shares from the extracted figures
Reconciler  compares derived vs standing prior, flags divergence
```

Both model passes are grounded in one document. Neither is asked what it *thinks*
the exposure is; both are asked what the document *says*.

Note where the arithmetic sits — again. The models extract revenue lines;
`derive_exposures()` divides. `15,360 / 48,000 = 32.0%` is computed in Python and
the division is printed in the output. If a model did that division nobody could
check it.

## The fabrication test is the important one

Pakistani cement companies typically disclose **local vs export**, not **north vs
south**. Asked for a north/south split, a model will often produce one anyway by
reasoning from plant locations — an estimate wearing a citation.

Tested behaviour on a realistic MLCF extraction:

```
[PASS] NO north exposure derived — report only splits local/export
[PASS] the gap is explicitly recorded in not_disclosed
[PASS] north/south prior flagged UNVERIFIABLE from this report
[PASS] action names where to source it instead (APCMA, company presentation)
```

The prior stays a prior. Confidence is not raised. And if the challenger reports
`major_issues`, `verify_from_report()` **halts before deriving anything** — the
alternative is laundering an invented number into a "verified" exposure, which is
precisely the failure this design exists to prevent.

## Reconciliation outcomes

| status | meaning | action |
|---|---|---|
| `confirmed` | derived within 20% of prior | raise confidence |
| `revised` | derived diverges materially | promote derived, retire prior |
| `new` | no prior existed | adopt |
| `unverifiable` | prior not evidenced by this document | keep confidence low, source elsewhere |

Divergence is the useful output, not agreement. A prior 67% off has been silently
distorting every impact estimate for that company.

On the FFL dairy test, derived cost shares (0.55 raw milk, 0.18 packaging)
matched the hand-entered priors exactly. That is **mild reassurance, not proof** —
one document agreeing with one prior.

## Where debate genuinely helps

`debate_interpretation()` runs bull vs bear on a **fixed, verified** figure set,
with both agents forbidden from introducing any number not supplied. The
adjudicator does not issue a verdict — it maps the disagreement, labelling each
point as **fact / interpretation / forecast** and naming the specific disclosure
that would settle it. It also checks whether either side smuggled in a figure,
which is disqualifying.

That is useful because the disagreement locates the actual investment question.
Debate is good for interpretation once facts are fixed; it is actively harmful
for establishing them.

## Suite

```bash
./run_tests.sh   # 53 + 49 + 33 + 31 + 29 = 195 assertions
```

## Honest position on automation

This gets exposure verification from *fully manual* to *reviewed*. It does not
get to *unattended*, and it should not:

- Segment note formats vary enormously; the mapping tables are deliberately
  conservative and will silently skip lines they cannot map unambiguously.
- Many exposures — regional splits, elasticities, pass-through rates — are simply
  **not in any annual report**. They need APCMA/PAMA/NFDC data, company
  presentations, or regression once history exists.
- `MATERIAL_DIVERGENCE` at 20% is a judgement call, not a derived threshold.
- A `confirmed` status means one document agreed with one prior. It is not truth.

Treat the output as a queue for human review, ordered by divergence. That is a
large improvement over reading every annual report by hand, and it is not the
same thing as the machine having verified anything.

---

# Part 7 — Streamlit Dashboard + GitHub Actions

```
dashboard.py              live web dashboard: drivers, companies, news
.github/workflows/refresh.yml  data refresh every 15 minutes
STREAMLIT_DEPLOYMENT.md   step-by-step deployment guide
```

## The setup

**GitHub Actions (every 15 min):**
```
Ingest → Extract drivers → Commit updated psxwatch.db
```

**Streamlit Cloud (free hosting):**
```
Read latest psxwatch.db from GitHub → Display live dashboard
```

The database is your only moving part. It lives in your repo, Actions writes to it, 
Streamlit reads from it.

## Deploy in 30 minutes

1. Add `ANTHROPIC_API_KEY` secret to GitHub repo settings
2. Push code (workflow auto-starts)
3. Go to share.streamlit.io → "Create app" → select this repo, main file `dashboard.py`
4. Wait 2 min for deployment
5. Share the URL

Cost: ~$1–3/month in Claude API calls. GitHub Actions and Streamlit Cloud are free.

**Full guide:** see STREAMLIT_DEPLOYMENT.md

## What the dashboard shows

- **Drivers tab:** latest external variables (cement dispatches, diesel prices, etc.) 
  with YoY changes
- **Companies tab:** ratio history for any listed company, trend charts
- **News tab:** deduplicated articles from 50 feeds, searchable
- **About tab:** architecture, data sources, next steps

Data updates automatically every 15 minutes as long as your Actions workflow is enabled.

## One caveat

Streamlit Community Cloud doesn't have built-in auth. If you need to restrict access:
- Use GitHub's authentication (only people with access to your repo can view)
- Or deploy to Railway/Render ($5–20/month) with your own auth layer

For a public investment analysis dashboard, Community Cloud is fine. For internal-only 
or commercial use, upgrade the hosting.
