"""
Solana Long-Tail Stablecoin Health Check: Streamlit dashboard.

Reads the data snapshot in snapshot/*.parquet (no API key needed),
builds labels from review.csv, then runs the SQL files in sql/ in order.

Run:  streamlit run app.py
"""
import glob
import os
import re

import duckdb
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

SNAPSHOT_DIR = "snapshot"
SQL_DIR = "sql"
CG_CREDIT = "Data by [CoinGecko API](https://www.coingecko.com/en/api)"

# Grade thresholds (documented in the README)
PEG_PASS, PEG_FAIL = 0.01, 0.05              # share of off-peg days
DEPTH_PASS, DEPTH_FAIL = 1_000_000, 100_000  # Solana DEX pool depth, USD
OFFPEG_BAND = 0.005                          # a day is off peg if |price - 1| > 0.5%
MIN_MEDIAN_VOLUME = 100_000                  # 90-day median daily volume (USD) needed to grade the peg
                                             # (same level as S&P Digital Assets Indices' liquidity screen)

# Status colors (each grade is also shown as a word, never by color alone)
GRADE_STYLE = {"Pass": "#0aac23", "Watch": "#fbb315", "Fail": "#dc3c3d", "No data": "#9c9c9c"}
SERIES_LONG_TAIL = "#257de0"
SERIES_REFERENCE = "#f47230"
REFERENCE = {"USDC", "USDT"}

TREATMENT_TEXT = {
    "non_usd": "Pegged to another currency (EUR, GBP, AUD, ...), so not compared with $1",
    "yield": "Yield-bearing: price is meant to rise above $1",
    "dead": "Discontinued by its issuer",
    "other": "Not a $1 stablecoin (e.g. a tokenized bond)",
    "stale": "Price data too thin to judge the peg",
}

st.set_page_config(page_title="Solana Long-Tail Stablecoin Health Check", layout="wide")


# ---------- Data ----------

def sql_body(path):
    """SQL text without comment lines; empty string if the file has no query yet."""
    lines = [l for l in open(path, encoding="utf-8") if not l.strip().startswith("--")]
    return "".join(lines).strip().rstrip(";")


@st.cache_resource(ttl="1h")  # reload at most hourly, so a new daily snapshot shows up
def load():
    """In-memory DuckDB with snapshot tables and the views from sql/. Returns (con, errors, built)."""
    con = duckdb.connect()
    for path in sorted(glob.glob(os.path.join(SNAPSHOT_DIR, "*.parquet"))):
        name = os.path.splitext(os.path.basename(path))[0]
        con.execute(f"create table {name} as select * from read_parquet('{path}')")

    errors = {}
    built = set()  # views that were created successfully
    for path in sorted(glob.glob(os.path.join(SQL_DIR, "*.sql"))):
        view = re.sub(r"^\d+_", "", os.path.splitext(os.path.basename(path))[0])
        body = sql_body(path)
        if not body:
            errors[view] = "not written yet"
            continue
        try:
            con.execute(f"create or replace view {view} as {body}")
            con.execute(f"select * from {view} limit 1").fetchall()
            built.add(view)
        except Exception as e:  # show the error in the app instead of crashing
            errors[view] = str(e).splitlines()[0]
    for view in ("labels", "peg", "peg_monthly", "liquidity", "health"):
        if view not in built and view not in errors:
            errors[view] = "query file missing"
    return con, errors, built


def df(con, query):
    return con.sql(query).df()


def ready(*views):
    """True only if every view was actually built."""
    return all(v in built for v in views)


def grade(value, pass_below, fail_above, higher_is_better=False):
    if value is None or pd.isna(value):
        return "No data"
    if higher_is_better:
        return "Pass" if value >= pass_below else ("Fail" if value < fail_above else "Watch")
    return "Pass" if value < pass_below else ("Fail" if value > fail_above else "Watch")


def add_grades(h):
    h = h.copy()
    h["peg_grade"] = h["offpeg_rate"].apply(lambda v: grade(v, PEG_PASS, PEG_FAIL))
    if "median_volume_90d" in h.columns:  # too little trading: the price cannot show the peg
        thin = h["median_volume_90d"].isna() | (h["median_volume_90d"] < MIN_MEDIAN_VOLUME)
        h.loc[thin, "peg_grade"] = "No data"
    h["liquidity_grade"] = h["pool_depth_usd"].apply(
        lambda v: grade(v, DEPTH_PASS, DEPTH_FAIL, higher_is_better=True))
    # Top-10 holder share is shown for reference only (see the table note), so it is not graded
    h["all_pass"] = (h["peg_grade"] == "Pass") & (h["liquidity_grade"] == "Pass")
    return h


def money(v):
    if v is None or pd.isna(v):
        return "–"
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(v) >= size:
            return f"${v / size:,.1f}".rstrip("0").rstrip(".") + unit
    return f"${v:,.0f}"


# ---------- Page ----------

base_con, errors, built = load()
con = base_con.cursor()  # one cursor per page run; the cached connection is shared by all visitors

st.title("Solana Long-Tail Stablecoin Health Check")
st.markdown(
    "**Before you hold or accept a Solana stablecoin other than USDC or USDT, check three things:** "
    "does it hold $1, can you sell it on Solana, and who holds it?"
)

if not glob.glob(os.path.join(SNAPSHOT_DIR, "*.parquet")):
    st.error("No data snapshot found. Run `python fetch.py`, `python labels.py`, then `python export.py`.")
    st.stop()

meta = df(con, "select * from meta order by fetched_at desc limit 1")
fetched = pd.to_datetime(meta["fetched_at"].iloc[0]).strftime("%Y-%m-%d %H:%M UTC")
st.caption(f"Snapshot: {fetched} · {CG_CREDIT} · Solana on-chain supply via Solana RPC")

latest = df(con, """
    select max(fetched_at) as t from stablecoins union all select max(fetched_at) from solana_pools
    union all select max(fetched_at) from holders union all select max(fetched_at) from solana_supply""")
if latest["t"].nunique() > 1:
    st.warning("The snapshot tables come from different fetch runs; some numbers may not line up. "
               "Run fetch.py and export.py again.")

if errors:
    with st.expander(f"Work in progress: {len(errors)} query file(s) not ready", expanded=False):
        for view, msg in errors.items():
            st.write(f"`{view}`: {msg}")

# Key findings (written by hand in findings.md, every sentence tied to a number below)
if os.path.exists("findings.md"):
    st.subheader("Key findings")
    st.markdown(open("findings.md", encoding="utf-8").read())

health = None
if ready("labels", "peg", "liquidity", "health"):
    health = add_grades(df(con, "select * from health"))

# ---------- Funnel ----------

st.subheader("How long is the long tail, really?")
if ready("labels"):
    n_all = meta["n_stablecoins_all"].iloc[0]
    n_sol = df(con, "select count(*) as n from labels")["n"].iloc[0]
    n_usd = df(con, "select count(*) as n from labels where treatment = 'usd'")["n"].iloc[0]
    stages = [("Stablecoins on CoinGecko", n_all),
              ("…with a Solana mint address", n_sol),
              ("…USD-pegged, active, usable price data", n_usd)]
    if health is not None:
        stages += [(f"…with ≥ {money(DEPTH_FAIL)} Solana DEX depth",
                    int((health["pool_depth_usd"] >= DEPTH_FAIL).sum())),
                   ("…holding $1 and liquid on Solana", int(health["all_pass"].sum()))]
    labels_, values = zip(*stages)
    blues = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#0f4a96"][: len(values)]
    fig = go.Figure(go.Funnel(y=list(labels_), x=list(values), marker={"color": blues},
                              textinfo="value", textposition="auto", hovertemplate="%{y}: %{x}<extra></extra>"))
    fig.update_layout(height=80 + 55 * len(values), margin=dict(l=10, r=10, t=10, b=10))
    st.plotly_chart(fig, width="stretch")
    st.caption(CG_CREDIT)
else:
    st.info("Funnel appears once labels are ready.")

# ---------- Health table ----------

st.subheader("Health check: USD stablecoins on Solana")
st.markdown(
    f"**Peg**: share of days more than {OFFPEG_BAND:.1%} away from $1 "
    f"(Pass < {PEG_PASS:.0%}, Fail > {PEG_FAIL:.0%}); graded No data when the 90-day median daily "
    f"trading volume is under {money(MIN_MEDIAN_VOLUME)} (the liquidity screen S&P uses for its digital asset "
    f"indices), because a thinly traded price cannot show whether the peg holds. "
    f"**Liquidity**: total size of the coin's Solana DEX pools, counting both tokens in each pool "
    f"(Pass ≥ {money(DEPTH_PASS)}, Fail < {money(DEPTH_FAIL)}); the amount you could actually sell is smaller, "
    f"roughly the other token's side of each pool. **Top 10 holders**: shown for reference, not graded, because a "
    f"stablecoin's largest holders are often its issuer, exchanges and DeFi protocols (USDC and USDT are in "
    f"the table for comparison)."
)
if health is not None:
    t = health.copy()
    t["group"] = t["symbol"].apply(lambda s: "Reference" if s in REFERENCE else "Long tail")
    t["CoinGecko"] = "https://www.coingecko.com/en/coins/" + t["id"]
    t["Solscan"] = "https://solscan.io/token/" + t["mint"]
    cols = ["symbol", "group", "peg_grade", "liquidity_grade",
            "offpeg_rate", "max_dev", "days", "median_volume_90d", "pool_depth_usd", "top_pool_share",
            "top10_pct", "holder_count", "solana_value_usd", "CoinGecko", "Solscan"]
    show = t[[c for c in cols if c in t.columns]]
    show = show.sort_values(["group", "solana_value_usd"], ascending=[False, False])

    def color_grade(v):
        c = GRADE_STYLE.get(v)
        return f"color: {c}; font-weight: 600" if c else ""

    styler = show.style.map(color_grade, subset=["peg_grade", "liquidity_grade"])
    st.dataframe(
        styler, hide_index=True, width="stretch",
        column_config={
            "symbol": "Coin", "group": "Group",
            "peg_grade": "Peg", "liquidity_grade": "Liquidity",
            "offpeg_rate": st.column_config.NumberColumn("Off-peg days", format="percent"),
            "max_dev": st.column_config.NumberColumn("Max deviation", format="percent"),
            "days": st.column_config.NumberColumn("Days of data"),
            "median_volume_90d": st.column_config.NumberColumn("Median daily volume 90d ($)", format="compact"),
            "pool_depth_usd": st.column_config.NumberColumn("Solana DEX depth ($)", format="compact"),
            "top_pool_share": st.column_config.NumberColumn("Largest pool share", format="percent"),
            "top10_pct": st.column_config.NumberColumn("Top 10 holders %", format="%.1f"),
            "holder_count": st.column_config.NumberColumn("Holders", format="localized"),
            "solana_value_usd": st.column_config.NumberColumn("Value on Solana ($)", format="compact"),
            "CoinGecko": st.column_config.LinkColumn("CoinGecko", display_text="open"),
            "Solscan": st.column_config.LinkColumn("Solscan", display_text="open"),
        },
    )
    st.caption(f"{CG_CREDIT} · Value on Solana = on-chain supply (Solana RPC) × CoinGecko price")
else:
    st.info("The health table appears once SQL 1, 3 and 4 are written.")

# ---------- Risk matrix ----------

st.subheader("Holds $1, but can you sell it?")
if health is not None:
    PEG_ROWS = ["Pass", "Watch", "Fail", "No data"]
    LIQ_COLS = ["Pass", "Watch", "Fail"]
    TINT = {"good": "#e5f4e4", "watch": "#f9eeda", "bad": "#fbebeb", "none": "#f0efec"}

    def tint(peg, liq):
        if peg == "No data":
            return TINT["none"]
        if "Fail" in (peg, liq):
            return TINT["bad"]
        if "Watch" in (peg, liq):
            return TINT["watch"]
        return TINT["good"]

    def coin_names(peg, liq):
        part = health[(health["peg_grade"] == peg) & (health["liquidity_grade"] == liq)]
        part = part.sort_values("solana_value_usd", ascending=False)
        names = [f"<b>{c}</b>*" if c in REFERENCE else c for c in part["symbol"]]
        return ", ".join(names) if names else "–"

    cell = "padding:10px;border:2px solid var(--background-color, #fff);color:#1f1f1f;vertical-align:top"
    head = "padding:8px;font-weight:600;text-align:left"
    html = [f"<table style='width:100%;border-collapse:collapse;font-size:14px'>",
            f"<tr><th style='{head}'>Peg ↓ / Liquidity →</th>"
            + "".join(f"<th style='{head}'>{c}</th>" for c in LIQ_COLS) + "</tr>"]
    for peg in PEG_ROWS:
        row = f"<tr><th style='{head}'>{peg}</th>"
        for liq in LIQ_COLS:
            row += f"<td style='{cell};background:{tint(peg, liq)}'>{coin_names(peg, liq)}</td>"
        html.append(row + "</tr>")
    html.append("</table>")
    st.markdown("".join(html), unsafe_allow_html=True)
    st.caption("Rows: peg grade. Columns: Solana DEX liquidity grade. * = reference coin (USDC, USDT). "
               "Top-left holds $1 and is liquid on Solana; the Peg Pass / Liquidity Fail cell holds $1 "
               "but is hard to sell on Solana; No data = too little trading to judge the peg. " + CG_CREDIT)
else:
    st.info("The risk matrix appears once the health table is ready.")

# ---------- One coin ----------

st.subheader("Look at one coin")
if ready("labels"):
    coins = df(con, "select symbol from labels where treatment = 'usd' order by symbol")["symbol"].tolist()
    default = coins.index("PYUSD") if "PYUSD" in coins else 0
    pick = st.selectbox("Coin", coins, index=default)
    p = df(con, f"""
        select p.date, p.price_usd from price_history p join labels l on p.id = l.id
        where l.symbol = '{pick}' order by p.date""")
    fig = go.Figure()
    fig.add_hrect(y0=1 - OFFPEG_BAND, y1=1 + OFFPEG_BAND, fillcolor="#9c9c9c", opacity=0.15, line_width=0)
    fig.add_trace(go.Scatter(x=p["date"], y=p["price_usd"], mode="lines", line={"width": 2, "color": SERIES_LONG_TAIL},
                             name=pick, hovertemplate="%{x|%Y-%m-%d}: $%{y:.4f}<extra></extra>"))
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                      yaxis=dict(title="Price (USD)", tickformat=".3f"), hovermode="x unified")
    st.plotly_chart(fig, width="stretch")
    st.caption(f"Gray band = $1 ± {OFFPEG_BAND:.1%}. " + CG_CREDIT)

    if ready("peg_monthly"):
        m = df(con, f"select month, offpeg_days, change from peg_monthly where symbol = '{pick}' order by month")
        if len(m) and m["offpeg_days"].sum() > 0:
            fig = go.Figure(go.Bar(x=m["month"], y=m["offpeg_days"], marker_color=SERIES_LONG_TAIL,
                                   customdata=m["change"],
                                   hovertemplate="%{x|%Y-%m}: %{y} off-peg days (change %{customdata:+})<extra></extra>"))
            fig.update_layout(height=240, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="Off-peg days")
            st.plotly_chart(fig, width="stretch")
        else:
            st.caption("No off-peg days in any month.")

# ---------- Excluded ----------

st.subheader("Left out of the health check, and why")
if ready("labels"):
    ex = df(con, """
        select l.symbol, l.treatment, l.note, s.price_usd
        from labels l
        join (select id, arg_max(price_usd, fetched_at) as price_usd from stablecoins group by id) s
          on l.id = s.id
        where l.treatment <> 'usd'
        order by l.treatment, l.symbol""")
    ex["reason"] = ex["treatment"].map(TREATMENT_TEXT).fillna(ex["treatment"])
    ex["note"] = ex["note"].fillna("")
    st.dataframe(ex[["symbol", "reason", "price_usd", "note"]], hide_index=True, width="stretch",
                 column_config={"symbol": "Coin", "reason": "Why left out",
                                "price_usd": st.column_config.NumberColumn("Price (USD)", format="%.4f"),
                                "note": "Review note"})

st.divider()
st.caption(
    "Method: CoinGecko stablecoin category → coins with a Solana mint → classified with CoinGecko's own "
    "categories plus manual review of every conflict (review.csv). Peg uses 365 days of daily prices; "
    "liquidity and holders are the latest snapshot. Coins that already died are not in CoinGecko's list, "
    "so results describe today's coins only. " + CG_CREDIT
)
