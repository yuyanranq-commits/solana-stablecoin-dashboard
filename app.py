"""
Solana Long-Tail Stablecoin Health Check: the dashboard (last step of the pipeline).

Logic:
  1. Load the data snapshot (snapshot/*.parquet) into an in-memory DuckDB, so no API key is needed.
  2. Run the SQL files in sql/ in order. Each file becomes a view named after it (01_peg.sql -> peg),
     so later files can use earlier results. The last one, health, has one row per coin.
  3. Grade each coin in Python with the thresholds below (kept here so they are easy to see and change).
  4. Draw the page: funnel, health table, risk matrix, stress test, one-coin chart, coins left out.

Run:  python -m streamlit run app.py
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

# Grade thresholds. Each is anchored to something outside this project (see the README),
# and each can be changed here to test how sensitive the results are.
PEG_PASS, PEG_FAIL = 0.01, 0.05              # share of off-target days: Pass under 1%, Fail over 5%
DEPTH_PASS, DEPTH_FAIL = 1_000_000, 100_000  # exit liquidity on Solana, USD: Pass from $1M, Fail under $100K
OFFPEG_BAND = 0.005                          # a day is off target if the price is more than 0.5% away
                                             # (USDC and USDT never moved more than about 0.25% all year)
TREASURY_HINT = 30                           # largest unidentified holder above this % of supply may be the issuer
RETAIL_MIN_OUT = 98                          # selling $100 through Jupiter must return at least $98
                                             # (the same 2% yardstick), otherwise liquidity fails
HUGE_WALLET = 100_000_000                    # bigger than any Solana pool: usually the issuer or a custodian
SINGLE_WALLET = 90                           # one unidentified wallet above this % of supply = mostly one wallet
MIN_DAYS = 30                                # fewer days of price history than this: too new to judge
MIN_MEDIAN_VOLUME = 100_000                  # 90-day median daily volume (USD) needed to grade the peg
                                             # (the median daily value traded S&P's digital asset indices have long required)

# Status colors (each grade is also shown as a word, never by color alone)
GRADE_STYLE = {"Pass": "#0aac23", "Watch": "#fbb315", "Fail": "#dc3c3d", "Thin trading": "#9c9c9c",
               "Too new": "#9c9c9c",
               "No data": "#9c9c9c"}
SERIES_LONG_TAIL = "#257de0"
SERIES_REFERENCE = "#f47230"
REFERENCE = {"USDC", "USDT"}

GRADED = ("usd", "non_usd", "yield")  # treatments that get a health check
GRADED_SQL = "('usd', 'non_usd', 'yield')"
TREATMENT_TEXT = {
    "non_usd": "Pegged to another currency, but its currency is unknown",
    "yield": "Yield-bearing: price is meant to rise above $1",
    "dead": "Discontinued by its issuer",
    "other": "Not a $1 stablecoin (e.g. a tokenized bond)",
    "stale": "Price data too thin to judge the peg",
    "unreviewed": "Newly listed on CoinGecko, not reviewed yet",
}

st.set_page_config(page_title="Solana Long-Tail Stablecoin Health Check", layout="wide")
# Readability: larger body text, captions dark enough to read, a clear size step for section titles
st.markdown("""<style>
[data-testid="stMarkdownContainer"] p, [data-testid="stMarkdownContainer"] li { font-size: 1.06rem; line-height: 1.6; }
[data-testid="stCaptionContainer"], [data-testid="stCaptionContainer"] p { font-size: 0.95rem !important; color: #4a4a4a !important; }
h2 { font-size: 1.9rem !important; padding-top: 1.6rem !important; }
.big-grade { font-size: 1.6rem; font-weight: 700; line-height: 1.2; }
.big-count { font-size: 2.4rem; font-weight: 700; line-height: 1.1; }
[data-testid="stMetricValue"], [data-testid="stMetricValue"] * { font-size: 2.6rem !important; font-weight: 700 !important; line-height: 1.2 !important; }
[data-testid="stMetricLabel"] p { font-size: 1rem !important; }
</style>""", unsafe_allow_html=True)


# ---------- Data: load the snapshot and build the views from sql/ ----------

def sql_body(path):
    """SQL text without comment lines; empty string if the file has no query yet."""
    lines = [l for l in open(path, encoding="utf-8") if not l.strip().startswith("--")]
    return "".join(lines).strip().rstrip(";")


def data_version():
    """Changes whenever a snapshot file, SQL file or review.csv changes (each refresh commit rewrites the snapshot),
    so load() below reloads at once instead of serving the old data until the cache expires."""
    files = (glob.glob(os.path.join(SNAPSHOT_DIR, "*.parquet")) + glob.glob(os.path.join(SQL_DIR, "*.sql"))
             + ["review.csv"])
    return tuple(sorted((f, os.path.getmtime(f), os.path.getsize(f)) for f in files))


@st.cache_resource(ttl="1h")  # cached per data_version: new data or SQL is picked up right away
def load(version):
    """In-memory DuckDB with snapshot tables and the views from sql/. Returns (con, errors, built).
    version is only the cache key (see data_version)."""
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
            errors[view] = "empty query file"
            continue
        try:
            con.execute(f"create or replace view {view} as {body}")
            con.execute(f"select * from {view} limit 1").fetchall()
            built.add(view)
        except Exception as e:  # show the error in the app instead of crashing
            errors[view] = str(e).splitlines()[0]
    for view in ("labels", "peg", "peg_monthly", "liquidity", "whales", "drawdown", "health"):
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


def coin_type(row):
    if row.get("check_type") == "drawdown":
        return "Yield-bearing"
    cur = row.get("currency")
    return "USD" if cur in (None, "USD") or pd.isna(cur) else f"{cur} stablecoin"


def add_grades(h):
    """Turn the numbers into grades. Overall pass = price check Pass and liquidity Pass."""
    h = h.copy()
    h["type"] = h.apply(coin_type, axis=1)
    h["peg_grade"] = h["offpeg_rate"].apply(lambda v: grade(v, PEG_PASS, PEG_FAIL))
    if "median_volume_90d" in h.columns:  # almost nobody trades it: the price is stale, so do not grade it
        thin = h["median_volume_90d"].isna() | (h["median_volume_90d"] < MIN_MEDIAN_VOLUME)
        h.loc[thin, "peg_grade"] = "Thin trading"
    if "days" in h.columns:  # a few days of prices say nothing about a whole year
        h.loc[h["days"].fillna(0) < MIN_DAYS, "peg_grade"] = "Too new"
    liq_col = "exit_liquidity_usd" if "exit_liquidity_usd" in h.columns else "pool_depth_usd"
    h["liquidity_grade"] = h[liq_col].apply(
        lambda v: grade(v, DEPTH_PASS, DEPTH_FAIL, higher_is_better=True))
    if "retail_status" in h.columns:  # a normal user must be able to sell $100 without a big loss
        no_route = h["retail_status"] == "NO_ROUTE"
        big_loss = h["retail_usdc_out"].notna() & (h["retail_usdc_out"] < RETAIL_MIN_OUT)
        h.loc[no_route | big_loss, "liquidity_grade"] = "Fail"
        # Pass needs a real $100 quote too: if it could not be fetched, liquidity is at most Watch
        no_quote = ~h["retail_status"].isin(["OK", "NO_ROUTE"])
        h.loc[no_quote & (h["liquidity_grade"] == "Pass"), "liquidity_grade"] = "Watch"
    # Overall result = price + liquidity. Holders are shown for information only: without verified
    # labels, the largest unidentified wallet of a big coin is often its issuer or a custodian.
    checks = ["peg_grade", "liquidity_grade"]
    h["all_pass"] = (h[checks] == "Pass").all(axis=1)
    return h


def money(v):
    if v is None or pd.isna(v):
        return "–"
    for unit, size in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if abs(v) >= size:
            return f"${v / size:,.1f}".rstrip("0").rstrip(".") + unit
    return f"${v:,.0f}"


# ---------- Page ----------

base_con, errors, built = load(data_version())
con = base_con.cursor()  # one cursor per page run; the cached connection is shared by all visitors

st.title("Solana Long-Tail Stablecoin Health Check")
st.markdown(
    "**Before you hold or accept a Solana stablecoin other than USDC or USDT, check two things:** "
    "does it hold its peg, and can you sell it on Solana? Pick a coin below for a quick answer, "
    "or scroll down for every coin side by side."
)

if not glob.glob(os.path.join(SNAPSHOT_DIR, "*.parquet")):
    st.error("No data snapshot found. Run `python fetch.py`, `python labels.py`, then `python export.py`.")
    st.stop()

meta = df(con, "select * from meta order by fetched_at desc limit 1")
fetched = pd.to_datetime(meta["fetched_at"].iloc[0], utc=True).strftime("%Y-%m-%d %H:%M UTC")  # always UTC
age_h = (pd.Timestamp.now(tz="UTC") - pd.to_datetime(meta["fetched_at"].iloc[0], utc=True)).total_seconds() / 3600
age_text = "less than 1 hour ago" if age_h < 1 else f"{age_h:.0f} hour{'' if round(age_h) == 1 else 's'} ago"
st.caption(f"Data updated {fetched} ({age_text}; refreshed automatically about every 6 hours) · "
           f"{CG_CREDIT} · Solana on-chain supply via Solana RPC · Exit quotes via Jupiter")

if age_h > 9:  # a scheduled refresh was missed or is late
    st.info(f"The automatic refresh is running late: the numbers below are from {fetched}.")

latest = df(con, """
    select max(fetched_at) as t from stablecoins union all select max(fetched_at) from solana_pools
    union all select max(fetched_at) from holders union all select max(fetched_at) from solana_supply""")
if latest["t"].nunique() > 1:
    st.warning("The snapshot tables come from different fetch runs; some numbers may not line up. "
               "Run fetch.py and export.py again.")

if errors:
    with st.expander(f"{len(errors)} query file(s) could not be built", expanded=False):
        for view, msg in errors.items():
            st.write(f"`{view}`: {msg}")

health = None
if ready("labels", "peg", "liquidity", "health"):
    health = add_grades(df(con, "select * from health"))

# ---------- Check a coin: the question a holder actually asks ----------
# Logic: one coin in, a short plain-English answer out. Same grades as the table below, with the reason
# behind each one, so a user does not have to read the whole page to answer "what about my coin?".
GRADE_COLOR = {"Pass": "green", "Watch": "orange", "Fail": "red"}


HEX = {"green": "#0a8f1e", "orange": "#c77c00", "red": "#c62828", "gray": "#6b6b6b"}


def badge(g):
    return f":{GRADE_COLOR.get(g, 'gray')}[**{g}**]"


def big_grade(label, g):
    color = HEX[GRADE_COLOR.get(g, "gray")]
    return f"**{label}**<br><span class='big-grade' style='color:{color}'>{g}</span>"


def price_reason(r):
    if r["peg_grade"] == "Thin trading":
        return (f"Only {money(r['median_volume_90d'])} traded per day (90-day median) across every chain and "
                "exchange CoinGecko tracks, not just Solana. With so little trading, its price can be days old, "
                "so it is not graded.")
    if r["peg_grade"] == "Too new":
        return f"Only {r['days']:.0f} days of price history, too few to judge."
    if pd.isna(r.get("offpeg_rate")):
        return "No price history in this snapshot."
    if r["check_type"] == "drawdown":
        target = "below its own previous high (it is a yield-bearing coin, so it should only go up)"
    elif r["currency"] == "USD":
        target = "away from $1"
    else:
        target = f"away from that day's {r['currency']} exchange rate"
    if r["offpeg_rate"] == 0:
        return f"Never more than {OFFPEG_BAND:.1%} {target} in the last {r['days']:.0f} days."
    return f"More than {OFFPEG_BAND:.1%} {target} on {r['offpeg_rate']:.1%} of the last {r['days']:.0f} days."


def holder_result(r):
    """The stress test in one line, in the same four groups as the stress-test section: (title, colour, text)."""
    pct, usd = r.get("largest_unknown_pct"), r.get("largest_unknown_usd")
    status, frac = r.get("exit_status"), r.get("exit_fraction_2pct")
    if status == "NO_UNKNOWN_HOLDER" or pd.isna(pct):
        return ("No unknown holder", "green",
                "Every big holder among the top 40 is a known name or a pool, so there is no unknown wallet to test.")
    who = f"The biggest unknown holder has {pct:.1f}% of the Solana supply" + (f" ({money(usd)})" if pd.notna(usd) else "")
    if status == "REF_NO_ROUTE":
        text = (who + ". Jupiter found no way to sell even $100, so it could not be tested. This is not a sign "
                "of safety: there is no Solana market to test against.")
        if pct > SINGLE_WALLET:
            text += (" One wallet holding almost all the supply is often the issuer's unissued stock, so very little "
                     "is actually in circulation.")
        return ("Not testable", "gray", text)
    if r.get("peg_grade") == "Too new" or pd.isna(usd):  # dollar values of brand-new coins are unreliable
        return ("Not testable", "gray", f"The biggest unknown holder has {pct:.1f}% of the Solana supply. "
                                        "There is too little data to test it.")
    share = 0 if pd.isna(frac) else frac
    if share >= 1:
        return ("Could sell all of it", "green", who + ", and all of it could be sold within 2%.")
    if share >= 0.1:
        return ("Could sell part of it", "orange", who + f"; about {share:.0%} of it could be sold within 2%.")
    if usd >= HUGE_WALLET:
        return ("Almost none, but the wallet is huge", "gray",
                who + "; at most 1% could be sold within 2%. A wallet this big is usually the issuer or a custodian, "
                      "who redeem directly, so this is not a warning on its own.")
    return ("Almost none: the warning sign", "red",
            who + "; at most 1% could be sold within 2%. If this holder sold, the price on Solana would drop for "
                  "everyone else.")


def liquidity_reason(r):
    if pd.isna(r.get("exit_liquidity_usd")):
        text = "Its Solana pool data did not load in this run, so exit liquidity is unknown."
    elif not r.get("pool_count"):
        text = "It has no Solana DEX pool at all."
    else:
        text = f"{money(r['exit_liquidity_usd'])} on the side of its Solana pools that you can sell into."
    if r.get("retail_status") == "NO_ROUTE":
        text += " Jupiter found no way to sell even $100 of it."
    elif pd.notna(r.get("retail_usdc_out")):
        text += f" Selling $100 through Jupiter returns ${r['retail_usdc_out']:.2f}."
    else:
        text += " The $100 Jupiter quote was not available in this run."
    return text


def match_coin(listed, text):
    """Coins matching what the user typed: an option from the list, a symbol in any case, a Solana mint
    address, or else part of a coin's name (e.g. "paypal")."""
    hit = listed[(listed["label"] == text) | (listed["symbol"].str.lower() == text.lower())
                 | (listed["mint"] == text)]
    if hit.empty:
        hit = listed[listed["name"].fillna("").str.lower().str.contains(text.lower(), regex=False)]
    return hit


st.subheader("Check a coin")
if health is not None and ready("labels"):
    listed = df(con, """
        select l.id, l.symbol, l.treatment, l.note, s.name, s.mint
        from labels l
        left join (select id, arg_max(name, fetched_at) as name, arg_max(mint, fetched_at) as mint
                   from stablecoins group by id) s on s.id = l.id
        order by l.symbol""")
    # Each option shows symbol and name, so a user can click to browse or type either one to filter the list.
    # Anything else typed (another spelling, a Solana mint address) is matched below.
    listed["label"] = listed["symbol"] + "  ·  " + listed["name"].fillna("")
    typed = st.selectbox("Which Solana stablecoin do you hold, or plan to accept?", listed["label"].tolist(),
                         index=None, accept_new_options=True, key="check_coin_label",
                         placeholder="Click to choose from the list, or type a symbol, name or Solana mint address")
    pick = None
    if typed:
        text = typed.strip()
        hit = match_coin(listed, text)
        if hit.empty:
            st.info(f"'{text}' is not in CoinGecko's list of stablecoins on Solana. Check the spelling, or paste "
                    "the token's Solana mint address.")
        elif len(hit) > 1:
            st.info("More than one coin matches: " + ", ".join(hit["symbol"]) + ". Pick one from the list.")
        else:
            pick = hit["symbol"].iloc[0]
    st.session_state["check_coin"] = pick
    if pick:
        row = health[health["symbol"] == pick]
        with st.container(border=True):
            if row.empty:  # left out of the health check
                lab = listed[listed["symbol"] == pick].iloc[0]
                st.markdown(f"#### {pick} is not graded")
                st.markdown(f"{TREATMENT_TEXT.get(lab['treatment'], lab['treatment'])}. "
                            + (lab["note"] if isinstance(lab["note"], str) else ""))
            else:
                r = row.iloc[0]
                problems = []
                if r["liquidity_grade"] == "Fail":
                    problems.append("hard to sell on Solana")
                if r["peg_grade"] == "Fail":
                    problems.append("has not held its target")
                if r["all_pass"]:
                    head = "No exit problem found in this data"
                elif problems:
                    head = "Warning: " + " and ".join(problems)
                elif r["peg_grade"] in ("Thin trading", "Too new"):
                    head = "Not enough trading history to judge the price"
                else:
                    head = "Worth a closer look"
                st.markdown(f"#### {pick}: {head}")
                c1, c2 = st.columns(2)
                c1.markdown(big_grade("Price check", r["peg_grade"]), unsafe_allow_html=True)
                c1.markdown(price_reason(r))
                c2.markdown(big_grade("Liquidity on Solana", r["liquidity_grade"]), unsafe_allow_html=True)
                c2.markdown(liquidity_reason(r))
                if "exit_status" in r.index:
                    title, color, text = holder_result(r)
                    st.markdown(f"**If the biggest unknown holder sold** :gray[(stress test, for reference only, "
                                f"not graded)]: :{color}[**{title}**]  \n{text}")
                links = (f"[CoinGecko](https://www.coingecko.com/en/coins/{r['id']}) · "
                         f"[Solscan](https://solscan.io/token/{r['mint']})")
                st.caption(links)
            st.caption("Not a safety rating: reserves, redemption terms and contract risk are not checked.")

# ---------- Key findings: computed from the current data, so they change with every refresh ----------
def key_findings(h):
    lt = h[~h["symbol"].isin(REFERENCE)]
    n = len(lt)
    out = []
    ok = sorted(lt.loc[lt["all_pass"], "symbol"])
    refs = sorted(h.loc[h["all_pass"] & h["symbol"].isin(REFERENCE), "symbol"])
    out.append(f"**Only {len(ok)} of {n} long-tail stablecoins on Solana pass both checks**"
               + (f": {', '.join(ok)}" if ok else "")
               + (f" (plus the reference{'s' if len(refs) > 1 else ''} {' and '.join(refs)})." if refs else "."))
    trap = lt[(lt["peg_grade"] == "Pass") & (lt["liquidity_grade"] == "Fail")]
    if len(trap):
        t = trap.sort_values("median_volume_90d", ascending=False).iloc[0]
        where = ("yet has no Solana pool at all" if not t["pool_count"]
                 else f"yet only {money(t['exit_liquidity_usd'])} sits on the side of its Solana pools you can sell into")
        out.append(f"**A stable price does not mean you can sell.** {len(trap)} coin{'s' if len(trap) > 1 else ''} "
                   f"pass the price check but fail liquidity on Solana. {t['symbol']} trades about "
                   f"{money(t['median_volume_90d'])} a day across all markets, {where}.")
    # Pool values are priced with the coin's own price, so skip coins whose price check failed or is too new
    big = lt[(lt["pool_depth_usd"] >= 100_000) & ~lt["peg_grade"].isin(["Fail", "Too new"])].copy()
    if len(big):
        big["ratio"] = big["exit_liquidity_usd"] / big["pool_depth_usd"]
        b = big.sort_values("ratio").iloc[0]
        share = lt["exit_liquidity_usd"].sum() / lt["pool_depth_usd"].sum() if lt["pool_depth_usd"].sum() else 0
        # pool_depth_usd counts every pool (both sides, any token); exit_liquidity_usd counts only the
        # USDC / USDT / SOL side (sql/03). So the share below shrinks for two reasons: half of each pool is the
        # coin itself, and some pools are against tokens nobody can cash out.
        out.append(f"**Pool size overstates liquidity.** {b['symbol']}'s pools look like {money(b['pool_depth_usd'])}, "
                   f"but the side you can sell into holds {money(b['exit_liquidity_usd'])}. Across all long-tail "
                   f"coins, only about {share:.0%} of pool value is USDC, USDT or SOL that a seller could take out.")
    thin = int((lt["peg_grade"] == "Thin trading").sum())
    out.append(f"**{thin} of the {n} barely trade**: under {money(MIN_MEDIAN_VOLUME)} a day across all markets, "
               "too little to trust their price.")
    if "retail_status" in lt.columns:
        nr = int((lt["retail_status"] == "NO_ROUTE").sum())
        out.append(f"**{nr} of the {n} cannot be sold even for $100** through Jupiter, Solana's main swap router.")
    if "largest_unknown_pct" in lt.columns:
        one = sorted(lt.loc[lt["largest_unknown_pct"] > SINGLE_WALLET, "symbol"])
        if one:
            out.append(f"**For {len(one)} coin{'s' if len(one) > 1 else ''}, one unidentified wallet holds over "
                       f"{SINGLE_WALLET}% of the Solana supply** ({', '.join(one)}), so very little is actually "
                       "in circulation.")
    return out


if health is not None:
    st.subheader("Key findings")
    lt_ = health[~health["symbol"].isin(REFERENCE)]
    k1, k2, k3, k4 = st.columns(4)
    k1.metric("Pass both checks", f"{int(lt_['all_pass'].sum())} of {len(lt_)}", border=True)
    k2.metric("Price Pass, liquidity Fail", int(((lt_["peg_grade"] == "Pass") & (lt_["liquidity_grade"] == "Fail")).sum()),
              border=True)
    k3.metric("Barely traded", int((lt_["peg_grade"] == "Thin trading").sum()), border=True)
    if "retail_status" in lt_.columns:
        k4.metric("Cannot sell even $100", int((lt_["retail_status"] == "NO_ROUTE").sum()), border=True)
    st.caption(f"Long-tail coins only (USDC and USDT excluded). Computed from the data updated {fetched}, "
               "and recomputed at every refresh.")
    st.markdown("\n".join(f"- {line}" for line in key_findings(health)))

# ---------- Funnel: how many coins survive each step ----------

st.subheader("How long is the long tail, really?")
if ready("labels"):
    n_all = meta["n_stablecoins_all"].iloc[0]
    n_sol = df(con, "select count(*) as n from labels")["n"].iloc[0]
    n_graded = df(con, f"select count(*) as n from labels where treatment in {GRADED_SQL}")["n"].iloc[0]
    stages = [("Stablecoins on CoinGecko", n_all),
              ("…with a Solana mint address", n_sol),
              ("…active, with a known peg or yield design", n_graded)]
    if health is not None:
        liq_col = "exit_liquidity_usd" if "exit_liquidity_usd" in health.columns else "pool_depth_usd"
        last = "…passing the price and liquidity checks"
        stages += [(f"…with ≥ {money(DEPTH_FAIL)} exit liquidity on Solana",
                    int((health[liq_col] >= DEPTH_FAIL).sum())),
                   (last, int(health["all_pass"].sum()))]
    labels_, values = zip(*stages)
    blues = ["#84b9f3", "#519ced", "#257de0", "#1b64be", "#0f4a96"][: len(values)]
    fig = go.Figure(go.Funnel(y=list(labels_), x=list(values), marker={"color": blues},
                              textinfo="value", textposition="auto", textfont=dict(size=18),
                              hovertemplate="%{y}: %{x}<extra></extra>"))
    fig.update_layout(height=90 + 62 * len(values), margin=dict(l=10, r=10, t=10, b=10),
                      yaxis=dict(tickfont=dict(size=15, color="#1f1f1f")))
    st.plotly_chart(fig, width="stretch")
    st.caption(CG_CREDIT)
else:
    st.info("Funnel appears once labels are ready.")

# ---------- Health table ----------

st.subheader("Health check: stablecoins on Solana")
st.markdown(
    "Two checks are graded, and a coin passes only when both are **Pass**: "
    "**Price check** (did it stay at its target over the last year?) and "
    "**Liquidity on Solana** (could you actually sell it on Solana?)."
)
with st.expander("How the grades work"):
  st.markdown(
    f""
    f"- **Price check**: on how many days of the last year was the coin more than {OFFPEG_BAND:.1%} away "
    f"from its target? Pass under {PEG_PASS:.0%} of days, Fail over {PEG_FAIL:.0%}. The target is $1 for USD "
    f"coins and that day's exchange rate for other currencies (derived from CoinGecko's bitcoin prices in each "
    f"currency). Yield-bearing coins should only go up, so for them it counts days more than {OFFPEG_BAND:.1%} "
    f"below their own previous high. If the 90-day median daily trading volume is under "
    f"{money(MIN_MEDIAN_VOLUME)} (the level S&P's digital asset indices have long required), the price "
    f"is too thin to trust, so the coin is marked **Thin trading** instead of graded. A coin with less than {MIN_DAYS} days of price "
    f"history is marked **Too new**. Price and volume cover "
    f"all markets and chains, so Thin trading means the coin barely trades anywhere, not just on Solana.\n"
    f"- **Liquidity on Solana**: could you actually sell it on Solana? A pool holds two coins, and when you sell you can "
    f"only take the other one, so we count only the other side of each pool (exit liquidity), and only when it is "
    f"USDC, USDT or SOL: pools against worthless tokens can look like millions of dollars but cannot be cashed out. Pass at "
    f"{money(DEPTH_PASS)} or more, Fail under {money(DEPTH_FAIL)}. It also fails if selling $100 through "
    f"Jupiter returns less than ${RETAIL_MIN_OUT}, or Jupiter finds no route at all; a Pass needs both. Exit liquidity is what is there "
    f"to sell into, not an amount you are guaranteed to receive; the $100 quote is the real-trade check. A Fail is about the "
    f"Solana version only: the coin may trade well on other chains, but leaving from Solana then means "
    f"bridging it or redeeming it with the issuer, which costs extra time and fees.\n\n"
    f"The holder columns are information only, not graded (see the stress test below). Holder labels are "
    f"CoinGecko beta data; the raw top-10 share is shown for reference, since a stablecoin's top holders are "
    f"mostly exchanges, protocols, pools and the issuer."
)
TYPE_FILTER = ["All", "USD", "Other currencies", "Yield-bearing"]
if health is not None:
    view = st.radio("Show", TYPE_FILTER, horizontal=True, key="type_filter")
    if view == "USD":
        health_view = health[health["type"] == "USD"]
    elif view == "Other currencies":
        health_view = health[health["type"].str.endswith("stablecoin")]
    elif view == "Yield-bearing":
        health_view = health[health["type"] == "Yield-bearing"]
    else:
        health_view = health
    t = health_view.copy()
    t["group"] = t["symbol"].apply(lambda s: "Reference" if s in REFERENCE else "Long tail")
    if "retail_usdc_out" in t.columns:  # what selling about $100 of the coin returns now (Jupiter)
        t["retail_100"] = t["retail_usdc_out"]
    t["CoinGecko"] = "https://www.coingecko.com/en/coins/" + t["id"]
    t["Solscan"] = "https://solscan.io/token/" + t["mint"]
    cols = ["symbol", "type", "group", "peg_grade", "liquidity_grade",
            "offpeg_rate", "max_dev", "days", "median_volume_90d", "exit_liquidity_usd", "pool_depth_usd",
            "top_pool_share", "retail_100", "largest_unknown_pct", "largest_unknown_usd",
            "unknown_top10_pct", "labeled_pct", "program_pct",
            "n_holders_returned", "top10_pct",
            "holder_count", "solana_value_usd", "CoinGecko", "Solscan"]
    show = t[[c for c in cols if c in t.columns]]
    show = show.sort_values(["group", "solana_value_usd"], ascending=[False, False])

    def color_grade(v):
        c = GRADE_STYLE.get(v)
        return f"color: {c}; font-weight: 600" if c else ""

    styler = show.style.map(color_grade, subset=[c for c in ["peg_grade", "liquidity_grade"] if c in show.columns])
    st.dataframe(
        styler, hide_index=True, width="stretch",
        column_config={
            "symbol": "Coin", "type": "Type", "group": "Group",
            "peg_grade": "Price check", "liquidity_grade": "Liquidity on Solana",
            "exit_liquidity_usd": st.column_config.NumberColumn("Exit liquidity ($)", format="dollar", step=1),
            "largest_unknown_pct": st.column_config.NumberColumn("Largest unidentified holder %", format="%.1f"),
            "retail_100": st.column_config.NumberColumn("Sell $100 now → USDC back", format="%.2f"),
            "program_pct": st.column_config.NumberColumn("Program-controlled % (top 40)", format="%.1f"),
            "largest_unknown_usd": st.column_config.NumberColumn("Largest unidentified holder ($)",
                                                                  format="dollar", step=1),
            "unknown_top10_pct": st.column_config.NumberColumn("Top 10 unidentified %", format="%.1f"),
            "n_holders_returned": st.column_config.NumberColumn("Holders returned"),
            "labeled_pct": st.column_config.NumberColumn("Identified holders % (top 40)", format="%.1f"),
            "offpeg_rate": st.column_config.NumberColumn("Off-target days", format="percent"),
            "max_dev": st.column_config.NumberColumn("Max deviation / drop", format="percent"),
            "days": st.column_config.NumberColumn("Days of data"),
            "median_volume_90d": st.column_config.NumberColumn("Median daily volume 90d ($)", format="dollar", step=1),
            "pool_depth_usd": st.column_config.NumberColumn("Pool size, both sides ($)", format="dollar", step=1),
            "top_pool_share": st.column_config.NumberColumn("Largest pool share", format="percent"),
            "top10_pct": st.column_config.NumberColumn("Top 10 holders %", format="%.1f"),
            "holder_count": st.column_config.NumberColumn("Holders", format="%d"),
            "solana_value_usd": st.column_config.NumberColumn("Value on Solana ($)", format="dollar", step=1),
            "CoinGecko": st.column_config.LinkColumn("CoinGecko", display_text="open"),
            "Solscan": st.column_config.LinkColumn("Solscan", display_text="open"),
        },
    )
    st.caption(f"{CG_CREDIT} · Value on Solana = on-chain supply (Solana RPC) × CoinGecko price · "
               "Exit quotes: Jupiter")
    if "largest_unknown_pct" in t.columns:
        maybe_issuer = t[t["largest_unknown_pct"] > TREASURY_HINT]["symbol"].tolist()
        if maybe_issuer:
            with st.expander(f"{len(maybe_issuer)} coins where one unidentified holder owns over {TREASURY_HINT}% "
                             "of the supply"):
                st.markdown(", ".join(maybe_issuer) + ". This is often the issuer's own unlabeled treasury.")
else:
    st.info("The health table could not be built from the data snapshot.")

# ---------- Risk matrix: price check x liquidity, to find coins that hold $1 but cannot be sold ----------

st.subheader("Holds $1, but can you sell it?")
VERDICTS = [  # (group, tile colour, text colour, what it means); the order is the order on the map
    ("Holds $1, hard to sell", "#dc3c3d", "white", "Price check passes or is close, but liquidity on Solana fails."),
    ("Passes both checks", "#0aac23", "white", "Holds its target and can be sold on Solana."),
    ("Off target", "#8f1d1d", "white", "The price check fails: it has not held its target."),
    ("Worth a closer look", "#fbb315", "#1f1f1f", "No check fails, but at least one is only Watch."),
    ("Barely traded", "#e4e2dd", "#5f5f5f", "Too little trading or history to trust the price."),
]


def verdict(r):
    if r["all_pass"]:
        return "Passes both checks"
    if r["peg_grade"] in ("Thin trading", "Too new", "No data"):
        return "Barely traded"
    if r["peg_grade"] == "Fail":
        return "Off target"
    if r["liquidity_grade"] == "Fail":
        return "Holds $1, hard to sell"
    return "Worth a closer look"  # includes liquidity "No data": not failed, but needs another look


if health is not None:
    st.markdown(f"Each tile is one coin, grouped and coloured by its result; all tiles are the same size. "
                f"Showing **{view}** "
                f"({len(health_view)} coins); change this with the filter above the health table.")
    m = health_view.copy()
    m["verdict"] = m.apply(verdict, axis=1)
    # Every tile is the same size: "value on Solana" is unreliable for some coins (supply parked in one
    # wallet), so size would suggest an importance the data cannot support. Colour carries the result.
    m["size"] = 1.0
    m["text"] = ("Price " + m["peg_grade"] + "<br>Liquidity " + m["liquidity_grade"])
    labels, parents, values, marker, texts, hover, fonts = [], [], [], [], [], [], []
    for g, c, fc, meaning in VERDICTS:
        part = m[m["verdict"] == g].sort_values("solana_value_usd", ascending=False)
        if part.empty:
            continue
        labels.append(f"{g} ({len(part)})"); parents.append(""); values.append(part["size"].sum())
        marker.append(c); texts.append(""); hover.append(meaning); fonts.append(fc)
        for r in part.itertuples():
            labels.append(r.symbol + ("*" if r.symbol in REFERENCE else "")); parents.append(f"{g} ({len(part)})")
            values.append(r.size); marker.append(c); texts.append(r.text); fonts.append(fc)
            hover.append(f"Price check: {r.peg_grade}<br>Liquidity on Solana: {r.liquidity_grade}"
                         f"<br>Value on Solana: {money(r.solana_value_usd)}")
    fig = go.Figure(go.Treemap(
        labels=labels, parents=parents, values=values, branchvalues="total", sort=False,
        marker=dict(colors=marker, line=dict(width=2, color="white")),
        text=texts, customdata=hover, textinfo="label+text",
        texttemplate="<b>%{label}</b><br>%{text}", textfont=dict(color=fonts, size=13),
        hovertemplate="<b>%{label}</b><br>%{customdata}<extra></extra>",
        pathbar=dict(visible=False), tiling=dict(pad=2)))
    fig.update_layout(height=560, margin=dict(l=0, r=0, t=0, b=0))
    st.plotly_chart(fig, width="stretch")
    st.caption("Groups, in order: " + "; ".join(f"**{g}**: {meaning.rstrip('.')}" for g, _, _, meaning in VERDICTS)
               + f". Within a group, coins are ordered by value on Solana. * = reference coin (USDC, USDT). Click a group to "
               "zoom in. " + CG_CREDIT)

    with st.expander("Show as a table: price check x liquidity on Solana"):
        PEG_ROWS = ["Pass", "Watch", "Fail", "Thin trading"]
        if (health_view["peg_grade"] == "Too new").any():
            PEG_ROWS.append("Too new")
        if (health_view["peg_grade"] == "No data").any():  # missing price data: only shown when it occurs
            PEG_ROWS.append("No data")
        LIQ_COLS = ["Pass", "Watch", "Fail"]
        if (health_view["liquidity_grade"] == "No data").any():  # pool data failed to load: only shown when it occurs
            LIQ_COLS.append("No data")
        TINT = {"good": "#b9e4b4", "watch": "#f8d88f", "bad": "#f4b6b6", "none": "#dcdad5"}

        def tint(peg, liq):
            if peg in ("Thin trading", "Too new", "No data") or liq == "No data":
                return TINT["none"]
            if "Fail" in (peg, liq):
                return TINT["bad"]
            if "Watch" in (peg, liq):
                return TINT["watch"]
            return TINT["good"]

        def coin_names(peg, liq):
            part = health_view[(health_view["peg_grade"] == peg) & (health_view["liquidity_grade"] == liq)]
            part = part.sort_values("solana_value_usd", ascending=False)
            names = [f"<b>{c}</b>*" if c in REFERENCE else c for c in part["symbol"]]
            return ", ".join(names) if names else "–"

        cell = "padding:10px;border:2px solid var(--background-color, #fff);color:#1f1f1f;vertical-align:top"
        head = "padding:8px;font-weight:600;text-align:left"
        html = [f"<table style='width:100%;border-collapse:collapse;font-size:14px'>",
                f"<tr><th style='{head}'>Price check ↓ / Liquidity on Solana →</th>"
                + "".join(f"<th style='{head}'>{c}</th>" for c in LIQ_COLS) + "</tr>"]
        for peg in PEG_ROWS:
            row = f"<tr><th style='{head}'>{peg}</th>"
            for liq in LIQ_COLS:
                row += f"<td style='{cell};background:{tint(peg, liq)}'>{coin_names(peg, liq)}</td>"
            html.append(row + "</tr>")
        html.append("</table>")
        st.markdown("".join(html), unsafe_allow_html=True)
        st.caption(f"Showing: {view}. Rows: price check grade. Columns: Solana exit liquidity grade. * = reference coin (USDC, USDT). "
                   "Top-left holds $1 and is liquid on Solana; the Peg Pass / Liquidity Fail cell holds $1 "
                   "but is hard to sell on Solana; Thin trading = under " + money(MIN_MEDIAN_VOLUME) + " traded per day across "
                   "all markets, too little to judge the peg. " + CG_CREDIT)
else:
    st.info("The risk matrix appears once the health table is ready.")

# ---------- Stress test: could the largest unidentified wallet get out? ----------
# Logic: not graded. For the biggest coins that wallet is usually the issuer or a custodian, and without
# verified labels we cannot tell it apart from a whale, so the result is shown, not scored.

EXIT_LEVELS = ["Under 1%", "1%", "10%", "25%", "50%", "100%"]  # bottom to top


def exit_level(row):
    if row["exit_status"] == "NO_FILL_2PCT":
        return "Under 1%"
    if row["exit_status"] == "OK" and not pd.isna(row["exit_fraction_2pct"]):
        return f"{row['exit_fraction_2pct']:.0%}"
    return None


st.subheader("Stress test: if the biggest unknown holder sold, could the market take it?")
if health is not None and "exit_status" in health.columns:
    st.markdown(
        "**Not part of the grade.** For each coin we take its biggest holder that is neither a known name "
        "(exchange, protocol, issuer) nor a pool or vault, and ask Jupiter: how much of that wallet could be sold "
        "on Solana while losing at most 2%? Coins fall into four groups:"
    )
    hv = health_view.copy()
    hv["level"] = hv.apply(exit_level, axis=1)
    # Coins marked Too new are left out: a few days of data often come with placeholder supply values
    tested = hv[hv["level"].notna() & (hv["largest_unknown_usd"] > 0) & (hv["peg_grade"] != "Too new")].copy()
    frac = tested["exit_fraction_2pct"].fillna(0)  # NO_FILL_2PCT = under 1%
    groups = [
        ("Could sell all of it", "green",
         "The market could take the whole wallet within 2%. Nothing to worry about here.",
         tested[frac >= 1]),
        ("Could sell part of it", "orange",
         "Between 10% and 50% of the wallet could be sold within 2%.",
         tested[(frac >= 0.1) & (frac < 1)]),
        ("Almost none, but the wallet is huge", "gray",
         f"At most 1% could be sold, but the wallet holds over {money(HUGE_WALLET)}: more than any Solana pool. "
         "Such wallets are usually the issuer or a custodian, who redeem directly. Not a warning on its own.",
         tested[(frac < 0.1) & (tested["largest_unknown_usd"] >= HUGE_WALLET)]),
        ("Almost none: the warning sign", "red",
         f"At most 1% could be sold, and the wallet is under {money(HUGE_WALLET)}. If this holder sold, the "
         "price on Solana would drop for everyone else.",
         tested[(frac < 0.1) & (tested["largest_unknown_usd"] < HUGE_WALLET)]),
    ]
    cols = st.columns(4)
    for col, (title, color, meaning, g) in zip(cols, groups):
        with col.container(border=True):
            st.markdown(f"<span style='font-size:1.15rem;font-weight:700;color:{HEX[color]}'>{title}</span><br>"
                        f"<span class='big-count' style='color:{HEX[color]}'>{len(g)}</span> "
                        f"coin{'' if len(g) == 1 else 's'}", unsafe_allow_html=True)
            st.caption(meaning)
            g = g.sort_values("largest_unknown_usd", ascending=False)
            st.markdown("  \n".join(f"{r.symbol}: wallet {money(r.largest_unknown_usd)}" for r in g.itertuples())
                        or "–")
    st.caption("Wallet = the biggest unidentified holder's balance. Quotes are Jupiter estimates, not executed "
               "trades, and test a hypothetical sale; they do not predict that anyone will sell. "
               "Exit quotes: Jupiter · " + CG_CREDIT)

    with st.expander("Show every coin on one chart"):
        pts = tested.copy()
        if not pts.empty:
            pts["rank_in_level"] = pts.groupby("level")["largest_unknown_usd"].rank(ascending=False)
            low = pts["level"].isin(["Under 1%", "1%", "10%"])
            pts["label"] = pts["symbol"].where(low | (pts["rank_in_level"] <= 3), "")
            pts = pts.sort_values("largest_unknown_usd")
            pts["pos"] = pts.groupby("level").cumcount().map(lambda i: "top center" if i % 2 == 0 else "bottom center")
            pts["loss_all"] = pts["full_impact"].apply(lambda v: "no route" if pd.isna(v) else f"{v:.1%}")
            fig = go.Figure(go.Scatter(
                x=pts["largest_unknown_usd"], y=pts["level"], mode="markers+text", text=pts["label"],
                textposition=pts["pos"], textfont={"size": 11},
                marker={"size": 10, "line": {"width": 2, "color": "white"},
                        "color": [SERIES_REFERENCE if c in REFERENCE else SERIES_LONG_TAIL for c in pts["symbol"]]},
                customdata=pts[["symbol", "largest_unknown_pct", "loss_all"]],
                hovertemplate="<b>%{customdata[0]}</b><br>Largest unknown wallet: $%{x:,.0f} "
                              "(%{customdata[1]:.1f}% of supply)<br>Sellable within 2%: %{y}"
                              "<br>Loss if it sold everything: %{customdata[2]}<extra></extra>"))
            fig.add_vline(x=HUGE_WALLET, line_width=1, line_dash="dot", line_color="#9c9c9c")
            fig.update_layout(
                height=420, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                xaxis=dict(type="log", title="Biggest unidentified wallet (USD; each grid line is 10x more)",
                           gridcolor="#eeeeee"),
                yaxis=dict(type="category", categoryorder="array", categoryarray=EXIT_LEVELS,
                           title="Share of it sellable within 2%", gridcolor="#eeeeee"))
            st.plotly_chart(fig, width="stretch")
            st.caption(f"Each dot is one coin. Higher = more of the wallet could leave. Right of the dotted line = "
                       f"wallets over {money(HUGE_WALLET)}. Orange = reference coin (USDC, USDT). Showing: {view}.")

    no_route = hv[hv["exit_status"] == "REF_NO_ROUTE"]["symbol"].tolist()
    if no_route:
        st.markdown(f"**Not testable, Jupiter finds no route even for a $100 sale** ({len(no_route)}): "
                    + ", ".join(no_route))
    single = hv[hv["largest_unknown_pct"] > SINGLE_WALLET].sort_values("largest_unknown_pct", ascending=False)
    if not single.empty:
        st.markdown(f"**One unidentified wallet holds over {SINGLE_WALLET}% of the Solana supply** "
                    f"({len(single)}): "
                    + ", ".join(f"{r.symbol} ({r.largest_unknown_pct:.0f}%)" for r in single.itertuples())
                    + ". Their 'value on Solana' is mostly one wallet, often the issuer's unissued stock, "
                    "so very little is actually in circulation.")
    if "program_pct" in hv.columns:
        mostly_program = hv[hv["program_pct"] > 50]["symbol"].tolist()
        if mostly_program:
            st.markdown(f"**Over half of the supply sits in program-controlled addresses** "
                        f"({len(mostly_program)}): " + ", ".join(mostly_program)
                        + ". Counting these as whales would be misleading: they are mostly pools and vaults, "
                        "part of the market itself.")
else:
    st.info("Holder data is not available in this snapshot.")

# ---------- One coin ----------

st.subheader("One coin's year: when was it off target?")
if ready("labels"):
    coins = df(con, f"""select symbol, treatment, currency from labels
                        where treatment in {GRADED_SQL} order by symbol""")
    names = coins["symbol"].tolist()
    checked = st.session_state.get("check_coin")
    default = names.index(checked) if checked in names else (names.index("PYUSD") if "PYUSD" in names else 0)
    pick = st.selectbox("Coin", names, index=default)
    info = coins[coins["symbol"] == pick].iloc[0]
    p = df(con, f"""
        select p.date, p.price_usd from price_history p join labels l on p.id = l.id
        where l.symbol = '{pick}' order by p.date""")
    p["date"] = pd.to_datetime(p["date"])
    fig = go.Figure()
    OFF = "#dc3c3d"
    if info["treatment"] == "yield":
        p["line"] = p["price_usd"]
        p["previous_high"] = p["price_usd"].cummax()
        p["off"] = p["price_usd"] < p["previous_high"] * (1 - OFFPEG_BAND)
        fig.add_trace(go.Scatter(x=p["date"], y=p["previous_high"], mode="lines", name="Highest price so far",
                                 line={"width": 1, "color": "#9c9c9c", "dash": "dot"},
                                 hovertemplate="%{x|%Y-%m-%d} highest so far: $%{y:.4f}<extra></extra>"))
        y_title = "Price (USD)"
        what = f"more than {OFFPEG_BAND:.1%} below its highest price so far"
        guide = ("Blue line = daily price. Dotted line = highest price so far: a yield-bearing coin should only go "
                 f"up, so dropping more than {OFFPEG_BAND:.1%} below that line counts as off target.")
    else:
        cur = info["currency"] if isinstance(info["currency"], str) and info["currency"] else "USD"
        try:
            fx = df(con, f"select date, usd_per_unit from fx_rates where currency = '{cur}'")
            fx["date"] = pd.to_datetime(fx["date"])
        except Exception:
            fx = pd.DataFrame()
        if cur != "USD" and len(fx):
            p = p.merge(fx, on="date", how="inner")
            p["line"] = p["price_usd"] / p["usd_per_unit"]
            y_title = f"Value in {cur} (target = 1)"
            guide = (f"Blue line = the coin's daily value in {cur} (its USD price divided by that day's {cur} "
                     f"rate), so 1.000 means exactly one {cur}.")
        else:
            p["line"] = p["price_usd"]
            y_title = "Price (USD, target = $1)"
            guide = "Blue line = daily price; 1.000 means exactly $1."
        p["off"] = (p["line"] / 1 - 1).abs() > OFFPEG_BAND
        fig.add_hrect(y0=1 - OFFPEG_BAND, y1=1 + OFFPEG_BAND, fillcolor="#0aac23", opacity=0.12, line_width=0)
        what = f"more than {OFFPEG_BAND:.1%} away from its target"
        guide += f" Green band = within {OFFPEG_BAND:.1%} of the target, which is fine."
    fig.add_trace(go.Scatter(x=p["date"], y=p["line"], mode="lines", name=pick,
                             line={"width": 2, "color": SERIES_LONG_TAIL},
                             hovertemplate="%{x|%Y-%m-%d}: %{y:.4f}<extra></extra>"))
    offd = p[p["off"]]
    fig.add_trace(go.Scatter(x=offd["date"], y=offd["line"], mode="markers", name="Off target",
                             marker={"size": 7, "color": OFF, "line": {"width": 1, "color": "white"}},
                             hovertemplate="%{x|%Y-%m-%d}: %{y:.4f} (off target)<extra></extra>"))
    n_off, n_days = int(p["off"].sum()), len(p)
    months = p.assign(month=p["date"].dt.to_period("M").dt.to_timestamp()).groupby("month")["off"].sum()
    worst = months.idxmax() if n_off else None
    summary = f"**{pick}** was {what} on **{n_off} of {n_days} days**"
    if n_days:
        share = n_off / n_days
        summary += " (under 1%)." if 0 < share < 0.01 else f" ({share:.0%})."
    else:
        summary += "."
    if worst is not None:
        k = int(months.max())
        summary += f" Worst month: **{worst:%b %Y}**, {k} day{'' if k == 1 else 's'} off target."
    else:
        summary += " It stayed on target every day."
    st.markdown(summary)
    fig.update_layout(height=320, margin=dict(l=10, r=10, t=10, b=10), showlegend=False,
                      yaxis=dict(title=y_title, tickformat=".3f"), hovermode="closest")
    st.plotly_chart(fig, width="stretch")
    st.caption(guide + " Red dots = days off target. " + CG_CREDIT)

    if n_off:
        mm = months.reset_index()
        fig = go.Figure(go.Bar(x=mm["month"], y=mm["off"], marker_color=OFF, text=mm["off"].astype(int),
                               textposition="outside",
                               hovertemplate="%{x|%b %Y}: %{y} of the month's days off target<extra></extra>"))
        fig.update_layout(height=230, margin=dict(l=10, r=10, t=30, b=10),
                          title=dict(text="Days off target in each month (a full bar = the whole month)",
                                     font=dict(size=14)),
                          yaxis=dict(range=[0, 33], title="Days", dtick=10), xaxis=dict(dtick="M1", tickformat="%b %y"))
        st.plotly_chart(fig, width="stretch")

# ---------- Coins left out, and why (so nothing is dropped silently) ----------

st.subheader("Left out of the health check, and why")
if ready("labels"):
    ex = df(con, f"""
        select l.symbol, l.treatment, l.note, s.price_usd
        from labels l
        join (select id, arg_max(price_usd, fetched_at) as price_usd from stablecoins group by id) s
          on l.id = s.id
        where l.treatment not in {GRADED_SQL}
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
    "so results describe today's coins only. Holder labels are CoinGecko beta data and were not verified one by "
    "one; program-controlled addresses are not the same as verified pools or treasuries, and address "
    "classification may contain errors; an unidentified holder is not assumed to be malicious; too little trading is shown as Thin trading, under 30 days of history as Too new, and missing data as "
    "No data, none of them as Fail. "
    "This check does not cover reserves, redemption or contract permissions, so it cannot say that any coin is "
    "safe. Exit figures are Jupiter quotes (estimates), not executed trades. Price history is CoinGecko's "
    "price across all markets; pools, holders and quotes are Solana only. " + CG_CREDIT
)
