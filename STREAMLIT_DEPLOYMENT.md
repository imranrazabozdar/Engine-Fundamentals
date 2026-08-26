# Streamlit Dashboard Deployment Guide

## What you're building

A live dashboard that updates every 15 minutes:

```
GitHub Actions (runs every 15 min)
  ↓
  Fetch news → Extract drivers → Commit updated DB
  ↓
Streamlit Cloud (reads latest DB from GitHub)
  ↓
Live dashboard: drivers, impacts, news
```

The database (`psxwatch.db`) lives in your repo. GitHub Actions writes to it; Streamlit reads from it.

---

## Step 1: Set up GitHub Actions (15 min)

### 1a. Add ANTHROPIC_API_KEY secret

<cite index="15-1">You need your GitHub account to deploy to Streamlit Cloud</cite>, and you also need to store your API key where Actions can read it.

1. Go to your repo → Settings → Secrets and variables → Actions
2. Click "New repository secret"
3. Name: `ANTHROPIC_API_KEY`
4. Value: `sk-ant-...` (your API key)
5. Click "Add secret"

### 1b. Create the workflow file

The file `.github/workflows/refresh.yml` is already in your repo. It:
- Runs every 15 minutes (cron: `*/15 * * * *`)
- Fetches news with `python -m psxwatch.ingest`
- Extracts drivers with `python -m psxwatch.bridge`
- Commits and pushes the updated `psxwatch.db` to your repo

**Nothing else to do.** Once you push to main, the workflow auto-starts.

### 1c. Verify it's running

1. Go to your repo → Actions tab
2. You should see "Refresh data every 15 minutes" with green checkmarks
3. Each run shows how many articles and driver observations were stored

**First run will take ~3–5 minutes.** Subsequent runs are faster (cached dependencies).

---

## Step 2: Deploy to Streamlit Cloud (10 min)

### 2a. Create a Streamlit account

1. Go to [share.streamlit.io](https://share.streamlit.io)
2. Sign in with GitHub (it needs read access to your repo)
3. Click "Create app"

### 2b. Deploy dashboard.py

1. **Repository:** select your `psxwatch` repo
2. **Branch:** main
3. **Main file path:** `dashboard.py`
4. Click "Deploy"

Streamlit will:
- Clone your repo
- Install `requirements.txt`
- Run `streamlit run dashboard.py`
- Assign you a public URL like `https://psxwatch-xyz.streamlit.app`

**This takes ~2 min.** You'll see a spinning loading indicator; wait for it to finish.

### 2c. Set up auto-refresh in Streamlit

<cite index="11-1">Community Cloud apps update instantly when you push code changes</cite> to GitHub. For **data changes** (the DB file), you need to tell Streamlit to watch it.

In your repo, create `streamlit/config.toml`:

```toml
[client]
toolbarMode = "auto"

[logger]
level = "error"

[theme]
primaryColor = "#1f77b4"
backgroundColor = "#ffffff"
secondaryBackgroundColor = "#f0f2f6"
textColor = "#31333F"
font = "sans serif"
```

(Optional, just makes it prettier.)

**The dashboard will auto-refresh** because:
1. GitHub Actions commits new `psxwatch.db` every 15 min
2. Streamlit detects the change (via GitHub webhook)
3. Streamlit pulls the latest code + DB
4. Users who refresh their browser see new data

---

## Step 3: Test it end-to-end (10 min)

### 3a. Verify local dashboard works

```bash
cd psxwatch
python -m psxwatch.ingest      # fetch some news
python -m psxwatch.bridge      # extract drivers
streamlit run dashboard.py
```

Open http://localhost:8501 and check:
- ✅ "Drivers" tab shows latest observations
- ✅ "News" tab shows articles
- ✅ "Companies" tab shows ratios (if you've run `python -m psxwatch.extract` before)

If data is missing, check which step failed (ingest or bridge) and fix the feed URLs or segmentation notes.

### 3b. Verify GitHub Actions runs

```bash
git push  # push any local changes
# Wait 15 minutes for the next scheduled run, or
# Go to Actions tab → "Refresh data" → click "Run workflow"
```

Check the workflow run logs:
- ✅ "Fetch and dedupe news articles" should show article count
- ✅ "Extract driver observations" should show driver count
- ✅ "Commit and push updated database" should push the new DB

If commits don't show up, check that ANTHROPIC_API_KEY secret was added correctly (capitalization matters).

### 3c. Verify Streamlit Cloud app updates

1. Go to your Streamlit app URL
2. Click the menu (☰) top-right → "Rerun"
3. Data should refresh from the latest `psxwatch.db` in GitHub

If data is stale, the DB might not have been committed. Check the Actions tab to see if the last run succeeded.

---

## Troubleshooting

| problem | diagnosis | fix |
|---|---|---|
| Actions workflow fails with "module not found" | dependency missing | add to `requirements.txt` + push |
| "API key invalid" error | ANTHROPIC_API_KEY secret not set | go to Settings → Secrets → verify capitalization |
| Streamlit shows old data after 15 min | DB not committed | check Actions run logs; look for "changed=true" |
| Streamlit shows "No data stored yet" | ingest/bridge didn't run | run locally first: `python -m psxwatch.ingest` |
| Feed URLs 404 | news sources changed URLs | edit `psxwatch/sources.py` and test each one locally |
| PSX scraper returns no filings | DOM selectors outdated | open dps.psx.com.pk in browser, inspect Network for XHR endpoint |

---

## Cost (2026)

| service | cost | notes |
|---|---|---|
| GitHub Actions | **free** | 2,000 free minutes/month; 15-min runs = ~200 runs = ~50 hours = well under limit |
| Streamlit Community Cloud | **free** | no authentication, no SLA, but sufficient for a dashboard |
| Anthropic API (ingest + bridge) | ~$0.05–0.15/day | 3 API calls per run (ingest triage, bridge extraction, maybe scenario); 96 runs/day |
| **Total** | **~$1.50–4.50/month** | entirely free except for Claude calls |

If you want dedicated hosting (auth, SLA, no cold starts), <cite index="8-1">Render or Railway cost $5–20/month</cite>.

---

## One-time setup checklist

- [ ] Push code to GitHub
- [ ] Add `ANTHROPIC_API_KEY` secret to repo settings
- [ ] Verify `.github/workflows/refresh.yml` exists
- [ ] Deploy to Streamlit Cloud (connect repo, select `dashboard.py`)
- [ ] Test locally: `streamlit run dashboard.py`
- [ ] Wait 15 min for first Actions run, verify DB committed
- [ ] Refresh Streamlit app, verify data appears

---

## Ongoing maintenance

**Every week:**
- Check Actions logs for failures (broken feed URLs, quota issues)
- If > 20% of feeds 404, update `sources.py`

**Every month:**
- Verify Streamlit app is responsive (cold starts OK, no timeouts)
- Review sample articles to spot extraction errors

**Every 3 months:**
- Spot-check one real PSX filing vs extracted numbers (most important)
- Verify one exposure prior against annual report (ensure drift < 20%)

---

## Next steps

1. **Push this code to GitHub** (make sure you ran `git init` first)
2. **Add the API key secret**
3. **Wait for the first Actions run** (scheduled every 15 min, or trigger manually)
4. **Deploy to Streamlit Cloud**
5. **Test by refreshing the dashboard**

You now have a live system. Every 15 minutes:
- News is fetched from 50 feeds
- Driver observations are extracted
- Your database updates
- The dashboard reflects the latest data

What to do if you want to add a feature (e.g., a new exposure, a different metric, a new data source): **file an issue in GitHub, and we can iterate from there.** With the code in git and tests in place, modifications are safe.
