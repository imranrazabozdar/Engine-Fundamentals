# HANDOFF — read this first

## 1. Is the code cumulative? Yes.

Every file from every stage is in this download. Nothing was dropped when new
parts were added. 23 files, ~5,700 lines, 195 passing assertions.

In earlier turns I only *displayed* the newly-written files, which is probably
what prompted the question — but the package itself has always contained
everything. Verify:

```bash
./run_tests.sh    # 53 + 49 + 33 + 31 + 29 = 195
```

## 2. Is the DATA saved? No. None of it.

This is the part that matters, and it is easy to misread.

**Zero data has ever persisted.** Every test run created `psxwatch.db`, used it,
and deleted it — deliberately, so tests start clean. Beyond that, the sandbox I
built this in is wiped between sessions. There is no articles table, no
`ratio_history`, no driver observations, no downloaded filings anywhere.

**And no real data has ever been collected.** My sandbox has no network access to
Pakistani sites — not PSX, not APCMA, not OGRA, not Business Recorder. Every
number you have seen me produce came from one of two places:

- **Your AGP figures**, which you supplied and which the ratio engine reproduces
  across 53 metrics. That validation is real.
- **Synthetic data I constructed** to exercise the logic — the cement companies,
  the dairy sign-divergence, the flood scenario, the peer medians, the segment
  extractions. Every one of those is invented input proving the *code paths*
  work. None of it is a finding about any real company.

So: the engine is tested. The system has never seen a real Pakistani filing.
Those are different claims and I don't want you conflating them.

## 3. Do you have to keep asking me to modify it? No — and you shouldn't.

**Download this now and put it in git.** Two reasons:

**This conversation has no memory.** Your memory setting is off, so if you open a
new chat I will not know this project exists. The code in this download is the
only record.

**Round-tripping through me is the slow way to work.** You know PSX far better
than I do — the exposure priors need your judgement, not my guesses. Own the
repo, edit it directly, and bring me specific problems.

```bash
unzip / download, then:
cd psxwatch
git init && git add -A && git commit -m "psxwatch initial"
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export ANTHROPIC_API_KEY=sk-ant-...
./run_tests.sh
```

Once tests pass locally, the data actually starts accumulating — the SQLite file
persists on your machine, which is the whole point and something my sandbox
could never demonstrate.

### When it IS worth bringing back to me

- "Here's `exposure.py`, add the banking sector" — paste the file, get it back
- "This feed URL 404s, here's the error" — specific and fixable
- "Here's a real PSX filing PDF, does the extractor handle it?" — genuinely useful,
  and something I have never been able to test
- "The Beneish score looks wrong on this real company" — bring the numbers

Paste the relevant file plus the problem. Don't ask me to remember; I won't.

## 4. First things to do yourself, in order

1. **`./run_tests.sh`** — confirm 195/195 on your machine.
2. **`python -m psxwatch.ingest`** — the first real test of anything. Expect
   30–40% of the 50 feed URLs to fail; I wrote them from knowledge of those
   publishers and could never verify one. Read the `!` lines and fix them.
3. **Build the PSX announcements scraper.** `announcements.py` has the structure
   but its DOM selectors are guesses — the portal is JS-heavy. Open it in a
   browser, watch the Network tab, use the XHR endpoint. This is the highest-value
   source in the system and the only genuinely primary one.
4. **Run one real filing through `extract.py`** and check the numbers by hand
   against the PDF. Until you do this, the extraction layer is unproven.
5. **Backfill `ratio_history`** — 8–12 periods per company. Everything in
   `context.py` is inert until it has data.
6. **Replace exposure priors with verified values** using `verify.py`, working
   down the divergence-ordered queue.

## 5. What is proven vs unproven

| Layer | Status |
|---|---|
| Ratio engine (`ratios.py`) | **Proven** — reproduces your AGP thread on 53 metrics |
| Forensic models | **Proven arithmetic** — synthetic golden cases, hand-computed |
| Transmission logic | **Proven** — sign flips, contribution margins, suppression |
| Validation / rejection rules | **Proven** — units errors, fabrication, stale drivers |
| Feed URLs | **Unproven** — never fetched one |
| PSX scraper | **Unproven** — selectors are guesses |
| PDF extraction | **Unproven** — never ran on a real filing |
| Exposure coefficients | **Priors, not measurements** — every one needs verifying |
| Any investment conclusion | **None have been produced from real data** |

The architecture is sound and tested. The data layer is entirely ahead of you.
That is the honest state of it.
