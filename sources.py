"""
Source registry.

Reality check on "50+ sources": Pakistani financial media does not have 50
independent, high-quality, machine-readable feeds. What you actually get is:

  ~12  genuinely distinct primary/near-primary sources (worth most of the signal)
  ~25  syndicated or aggregator feeds that largely re-publish the above
  ~15  international wires that occasionally cover Pakistan energy/macro

Counting to 50 is easy. The hard part is DEDUPLICATION — the same Reuters or APP
copy will arrive from eight outlets, and if you don't collapse it you will read
one story as eight confirmations and badly overweight it. See dedupe() in
ingest.py.

Tiers:
  1 = primary / regulatory / company filings  -> highest weight
  2 = quality financial press
  3 = general press, aggregators              -> lowest weight, dedupe aggressively
"""

FEEDS = [
    # ---------------------------------------------- Tier 1: primary & regulator
    # PSX company announcements are the single highest-value stream. PSX does not
    # publish a clean RSS feed, so this is scraped — see scrape_psx_notices().
    {"id": "psx_notices",  "name": "PSX Company Announcements", "tier": 1,
     "kind": "scrape", "url": "https://dps.psx.com.pk/announcements/companies"},
    {"id": "psx_notices_hp", "name": "PSX Historical Announcements", "tier": 1,
     "kind": "scrape", "url": "https://dps.psx.com.pk/notices"},
    {"id": "secp",         "name": "SECP Press Releases", "tier": 1,
     "kind": "scrape", "url": "https://www.secp.gov.pk/media-center/press-releases/"},
    {"id": "sbp",          "name": "State Bank of Pakistan Press", "tier": 1,
     "kind": "scrape", "url": "https://www.sbp.org.pk/press/index.htm"},
    {"id": "ogra",         "name": "OGRA Notifications", "tier": 1,
     "kind": "scrape", "url": "https://www.ogra.org.pk/"},
    {"id": "finmin",       "name": "Ministry of Finance", "tier": 1,
     "kind": "scrape", "url": "https://www.finance.gov.pk/press_releases.html"},
    {"id": "petroleum_div", "name": "Petroleum Division", "tier": 1,
     "kind": "scrape", "url": "https://www.mpnr.gov.pk/"},
    {"id": "nepra",        "name": "NEPRA", "tier": 1,
     "kind": "scrape", "url": "https://nepra.org.pk/"},
    {"id": "pbs",          "name": "Pakistan Bureau of Statistics", "tier": 1,
     "kind": "scrape", "url": "https://www.pbs.gov.pk/"},

    # ------------------------------------------------ Tier 2: financial press
    {"id": "brecorder",      "name": "Business Recorder", "tier": 2,
     "kind": "rss", "url": "https://www.brecorder.com/feeds/latest-news"},
    {"id": "brecorder_mkts", "name": "Business Recorder Markets", "tier": 2,
     "kind": "rss", "url": "https://www.brecorder.com/feeds/markets"},
    {"id": "brecorder_biz",  "name": "Business Recorder Business", "tier": 2,
     "kind": "rss", "url": "https://www.brecorder.com/feeds/business-finance"},
    {"id": "dawn_business",  "name": "Dawn Business", "tier": 2,
     "kind": "rss", "url": "https://www.dawn.com/feeds/business"},
    {"id": "tribune_biz",    "name": "Express Tribune Business", "tier": 2,
     "kind": "rss", "url": "https://tribune.com.pk/feed/business"},
    {"id": "thenews_biz",    "name": "The News Business", "tier": 2,
     "kind": "rss", "url": "https://www.thenews.com.pk/rss/1/8"},
    {"id": "mettis",         "name": "Mettis Global", "tier": 2,
     "kind": "rss", "url": "https://mettisglobal.news/feed/"},
    {"id": "profit",         "name": "Profit by Pakistan Today", "tier": 2,
     "kind": "rss", "url": "https://profit.pakistantoday.com.pk/feed/"},
    {"id": "bol_biz",        "name": "BOL News Business", "tier": 2,
     "kind": "rss", "url": "https://www.bolnews.com/business/feed/"},
    {"id": "arynews_biz",    "name": "ARY News Business", "tier": 2,
     "kind": "rss", "url": "https://arynews.tv/category/business/feed/"},
    {"id": "energyupdate",   "name": "Energy Update", "tier": 2,
     "kind": "rss", "url": "https://www.energyupdate.com.pk/feed/"},
    {"id": "pakobserver_biz", "name": "Pakistan Observer Business", "tier": 2,
     "kind": "rss", "url": "https://pakobserver.net/category/business/feed/"},
    {"id": "nation_biz",     "name": "The Nation Business", "tier": 2,
     "kind": "rss", "url": "https://www.nation.com.pk/rss/business"},
    {"id": "propakistani",   "name": "ProPakistani", "tier": 2,
     "kind": "rss", "url": "https://propakistani.pk/feed/"},
    {"id": "pk_revenue",     "name": "Pakistan Revenue (tax/FBR)", "tier": 2,
     "kind": "rss", "url": "https://pkrevenue.com/feed/"},
    {"id": "dailytimes_biz", "name": "Daily Times Business", "tier": 2,
     "kind": "rss", "url": "https://dailytimes.com.pk/category/business/feed/"},
    {"id": "app_biz",        "name": "Associated Press of Pakistan", "tier": 2,
     "kind": "rss", "url": "https://www.app.com.pk/feed/"},

    # --------------------------------------- Tier 3: general & sector adjacent
    {"id": "geo_biz",     "name": "Geo Business", "tier": 3,
     "kind": "rss", "url": "https://www.geo.tv/rss/1/3"},
    {"id": "samaa_biz",   "name": "Samaa Money", "tier": 3,
     "kind": "rss", "url": "https://www.samaa.tv/feed/"},
    {"id": "dunya_biz",   "name": "Dunya News Business", "tier": 3,
     "kind": "rss", "url": "https://dunyanews.tv/en/rss/Business"},
    {"id": "24news_biz",  "name": "24 News Business", "tier": 3,
     "kind": "rss", "url": "https://www.24newshd.tv/feed"},
    {"id": "minute_mirror", "name": "Minute Mirror", "tier": 3,
     "kind": "rss", "url": "https://minutemirror.com.pk/feed/"},
    {"id": "brecorder_op", "name": "Business Recorder Opinion", "tier": 3,
     "kind": "rss", "url": "https://www.brecorder.com/feeds/opinion"},
    {"id": "dawn_latest", "name": "Dawn Latest", "tier": 3,
     "kind": "rss", "url": "https://www.dawn.com/feeds/home"},
    {"id": "tribune_latest", "name": "Express Tribune Latest", "tier": 3,
     "kind": "rss", "url": "https://tribune.com.pk/feed/latest"},
    {"id": "thenews_latest", "name": "The News Latest", "tier": 3,
     "kind": "rss", "url": "https://www.thenews.com.pk/rss/1/1"},
    {"id": "pt_latest",   "name": "Pakistan Today", "tier": 3,
     "kind": "rss", "url": "https://www.pakistantoday.com.pk/feed/"},
    {"id": "customnews",  "name": "Customs News", "tier": 3,
     "kind": "rss", "url": "https://customnews.pk/feed/"},
    {"id": "pkkh_biz",    "name": "Pakistan Point Business", "tier": 3,
     "kind": "rss", "url": "https://www.urdupoint.com/en/rss/business.xml"},

    # ------------------------------------ International: commodity & macro
    {"id": "opec",        "name": "OPEC Press Releases", "tier": 2,
     "kind": "rss", "url": "https://www.opec.org/opec_web/en/rss/press_releases.xml"},
    {"id": "eia_today",   "name": "EIA Today in Energy", "tier": 2,
     "kind": "rss", "url": "https://www.eia.gov/rss/todayinenergy.xml"},
    {"id": "eia_press",   "name": "EIA Press", "tier": 3,
     "kind": "rss", "url": "https://www.eia.gov/rss/press_rss.xml"},
    {"id": "oilprice",    "name": "OilPrice.com", "tier": 3,
     "kind": "rss", "url": "https://oilprice.com/rss/main"},
    {"id": "rigzone",     "name": "Rigzone", "tier": 3,
     "kind": "rss", "url": "https://www.rigzone.com/news/rss/rigzone_latest.aspx"},
    {"id": "hcarbon",     "name": "Hydrocarbon Processing", "tier": 3,
     "kind": "rss", "url": "https://www.hydrocarbonprocessing.com/rss/news"},
    {"id": "worldoil",    "name": "World Oil", "tier": 3,
     "kind": "rss", "url": "https://www.worldoil.com/rss/news"},
    {"id": "imf_pk",      "name": "IMF Country News", "tier": 1,
     "kind": "rss", "url": "https://www.imf.org/en/News/RSS?Language=ENG"},
    {"id": "wb_pk",       "name": "World Bank Pakistan", "tier": 3,
     "kind": "rss", "url": "https://www.worldbank.org/en/news/rss.xml"},
    {"id": "adb_pk",      "name": "Asian Development Bank", "tier": 3,
     "kind": "rss", "url": "https://www.adb.org/news/rss"},
    {"id": "arabnews_pk", "name": "Arab News Pakistan", "tier": 3,
     "kind": "rss", "url": "https://www.arabnews.pk/rss.xml"},
    {"id": "gulfnews_biz", "name": "Gulf News Business", "tier": 3,
     "kind": "rss", "url": "https://gulfnews.com/rss?generatorName=business"},
    {"id": "aljazeera_biz", "name": "Al Jazeera Economy", "tier": 3,
     "kind": "rss", "url": "https://www.aljazeera.com/xml/rss/all.xml"},
    {"id": "scmp_biz",    "name": "SCMP Business (China/CPEC angle)", "tier": 3,
     "kind": "rss", "url": "https://www.scmp.com/rss/92/feed"},
]

TIER_WEIGHT = {1: 1.0, 2: 0.7, 3: 0.4}


def enabled_feeds(kinds=("rss",)):
    return [f for f in FEEDS if f["kind"] in kinds]
