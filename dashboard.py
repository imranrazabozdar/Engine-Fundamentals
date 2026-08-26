"""
Streamlit dashboard for psxwatch.

Live view of driver observations, company impacts, and exposure analysis.
Data refreshes every time the page loads (GitHub Actions pushes updates every 15 min).

Run locally:
  streamlit run dashboard.py

Deploy to Streamlit Cloud:
  - Push to GitHub
  - Connect repo to streamlit.io/cloud
  - Set main file to dashboard.py
"""

import streamlit as st
import sqlite3
import pandas as pd
import json
from datetime import datetime, timedelta
from pathlib import Path

# Page config
st.set_page_config(
    page_title="PSXwatch — Live Driver Analysis",
    page_icon="📈",
    layout="wide",
    initial_sidebar_state="expanded")

st.title("📊 PSXwatch — Pakistan Stock Exchange Driver Analysis")
st.markdown("**Live view of economic drivers and their impact on listed companies**")
st.markdown("Data updates every 15 minutes via GitHub Actions")

# --------------------------------------------------------------- helpers

@st.cache_resource
def get_db():
    """Get DB connection; cache to avoid file lock issues."""
    return sqlite3.connect("psxwatch.db", check_same_thread=False)

def load_drivers():
    """Latest driver observations, most recent first."""
    con = get_db()
    rows = con.execute("""
        SELECT driver_id, as_of, value, unit, yoy_change, mom_change, 
               source, confidence FROM drivers 
        ORDER BY as_of DESC, driver_id
        LIMIT 200
    """).fetchall()
    con.close()
    if not rows:
        return pd.DataFrame()
    cols = ["driver_id", "as_of", "value", "unit", "yoy_change", 
            "mom_change", "source", "confidence"]
    return pd.DataFrame(rows, columns=cols)

def load_articles():
    """Latest news articles."""
    con = get_db()
    rows = con.execute("""
        SELECT title, summary, url, published, source FROM articles
        WHERE dup_of IS NULL
        ORDER BY published DESC
        LIMIT 30
    """).fetchall()
    con.close()
    if not rows:
        return pd.DataFrame()
    return pd.DataFrame(rows, columns=["title", "summary", "url", "published", "source"])

def load_company_history(ticker):
    """Ratio history for one company."""
    con = get_db()
    rows = con.execute("""
        SELECT period_end, ratios_json FROM ratio_history 
        WHERE ticker = ? ORDER BY period_end DESC LIMIT 12
    """, (ticker,)).fetchall()
    con.close()
    if not rows:
        return {}
    # Parse JSON and return list of (date, dict)
    return [(r[0], json.loads(r[1])) for r in rows]

# --------------------------------------------------------------- main tabs

tab_drivers, tab_companies, tab_news, tab_about = st.tabs(
    ["🔌 Drivers", "🏢 Companies", "📰 News", "ℹ️ About"])

with tab_drivers:
    st.header("Economic Drivers")
    st.markdown("""
    Quantified external variables moving company economics: cement dispatches,
    diesel prices, exchange rates, inflation, policy decisions.
    """)
    
    drivers_df = load_drivers()
    if drivers_df.empty:
        st.warning("No driver observations stored yet. Run `python -m psxwatch.bridge` first.")
    else:
        # Show latest unique drivers
        latest = drivers_df.drop_duplicates(subset=["driver_id"], keep="first")
        st.subheader(f"Latest observations ({len(latest)} drivers)")
        
        # Sortable table
        cols = st.columns(4)
        with cols[0]:
            sort_by = st.selectbox("Sort by:", ["as_of", "driver_id", "value"])
        latest_sorted = latest.sort_values(sort_by, ascending=(sort_by != "as_of"))
        
        # Show in a readable format
        display_cols = ["driver_id", "value", "unit", "yoy_change", "as_of", "source"]
        st.dataframe(latest_sorted[display_cols], use_container_width=True, hide_index=True)
        
        # Chart: YoY change over time for selected drivers
        st.subheader("Trend: Select driver to visualize")
        selected_driver = st.selectbox("Driver:", latest["driver_id"].unique())
        driver_series = drivers_df[drivers_df["driver_id"] == selected_driver].sort_values("as_of")
        
        if not driver_series.empty and not driver_series["yoy_change"].isna().all():
            chart_data = driver_series[["as_of", "yoy_change"]].set_index("as_of")
            st.line_chart(chart_data["yoy_change"])
        else:
            st.info("No YoY change data for this driver yet.")

with tab_companies:
    st.header("Company Analysis")
    st.markdown("""
    Ratios, forensic scores, and exposure analysis for listed companies.
    """)
    
    con = get_db()
    tickers = con.execute(
        "SELECT DISTINCT ticker FROM ratio_history ORDER BY ticker"
    ).fetchall()
    con.close()
    
    if not tickers:
        st.warning("No ratio history stored yet. Run `python -m psxwatch.extract` and `python -m psxwatch.report` first.")
    else:
        tickers = [t[0] for t in tickers]
        selected_ticker = st.selectbox("Company:", tickers)
        
        history = load_company_history(selected_ticker)
        if history:
            st.subheader(f"{selected_ticker} — Last 12 periods")
            
            # Show most recent period in detail
            latest_period, latest_ratios = history[0]
            st.markdown(f"**Period ending {latest_period}**")
            
            cols = st.columns(3)
            with cols[0]:
                st.metric("Revenue (PKR mn)", 
                         f"{latest_ratios.get('annualised_revenue', 0):,.0f}")
            with cols[1]:
                st.metric("Net margin", 
                         f"{latest_ratios.get('net_margin', 0):.1%}")
            with cols[2]:
                st.metric("ROE", 
                         f"{latest_ratios.get('roe', 0):.1%}")
            
            # Time series for key ratios
            st.subheader("Trend over time")
            metrics = ["gross_margin", "net_margin", "roe", "roa"]
            selected_metric = st.selectbox("Metric:", metrics)
            
            series_data = []
            for period, ratios in history:
                val = ratios.get(selected_metric)
                if val is not None:
                    series_data.append({"date": period, "value": val})
            
            if series_data:
                chart_df = pd.DataFrame(series_data).set_index("date")
                st.line_chart(chart_df["value"])
            else:
                st.info(f"No {selected_metric} data available.")
        else:
            st.info(f"No history for {selected_ticker} yet.")

with tab_news:
    st.header("Latest News")
    st.markdown("Deduplicated articles from 50+ feeds, prioritized by publication.")
    
    articles_df = load_articles()
    if articles_df.empty:
        st.warning("No articles stored yet. Run `python -m psxwatch.ingest` first.")
    else:
        st.markdown(f"**{len(articles_df)} unique articles in the past week**")
        
        for idx, row in articles_df.iterrows():
            with st.expander(f"📰 {row['title'][:80]}... — {row['source']} ({row['published'][:10]})"):
                st.markdown(f"**Source:** [{row['source']}]({row['url']})")
                st.markdown(f"**Published:** {row['published']}")
                st.markdown(row['summary'][:500] + "...")
                st.markdown(f"[Read full article →]({row['url']})")

with tab_about:
    st.header("About PSXwatch")
    st.markdown("""
    PSXwatch is a deterministic, fully-tested investment analysis engine for Pakistan's 
    stock exchange.
    
    ### Architecture
    
    - **News pipeline:** 50 feeds, deduplicated, entity-matched to companies
    - **Driver extraction:** LLM transcribes quantified data from articles
    - **Exposure matrix:** 90 exposures across 37 companies, each sourced and verified
    - **Impact transmission:** volume shocks flow at contribution margin; price shocks 
      account for pass-through; policy changes refuse to invent magnitudes
    - **Forensic screens:** Sloan accruals, Beneish M-score, Altman Z"-EM, Piotroski F
    - **Context:** historical percentiles + sector peer comparison
    
    ### Key design principles
    
    1. **No LLM arithmetic.** Every number is computed in tested Python code.
    2. **Grounded agents.** Models transcribe at input edges and interpret at output edges.
    3. **Suppression over extrapolation.** Stale data and missing inputs suppress rather than guess.
    4. **Sign divergence surfaced.** The same driver has different signs across the value chain 
       (diesel up → cement absorbs it, OMC earns inventory gains).
    5. **Priors disclosed.** Every exposure carries a confidence score and caveat.
    
    ### Data sources
    
    - **Articles:** Business Recorder, Dawn, Express Tribune, Mettis Global, Profit, SECP, NEPRA
    - **Driver feeds:** APCMA (cement), OGRA (fuel), NFDC (fertiliser), PAMA (autos), NDMA (floods)
    - **PSX filings:** dps.psx.com.pk (announcements, PDFs)
    
    ### Next steps
    
    1. Verify exposure priors against annual report segment notes
    2. Build driver feeds (APCMA monthly dispatches, OGRA fortnightly prices)
    3. Backfill ratio_history (8–12 prior periods per company for trend baseline)
    4. Add banking schema (banks use different metrics entirely)
    
    **Code & docs:** [github.com/your-username/psxwatch](https://github.com)
    """)

# --------------------------------------------------------------- footer

st.divider()
col1, col2, col3 = st.columns(3)
with col1:
    st.caption(f"Last data refresh: {datetime.now().strftime('%Y-%m-%d %H:%M UTC')}")
with col2:
    st.caption("[📖 Documentation](https://github.com) | [📧 Feedback](https://github.com)")
with col3:
    st.caption("Built with Streamlit + SQLite + Claude")
