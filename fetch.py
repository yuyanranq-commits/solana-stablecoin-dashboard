"""
Solana Long-Tail Stablecoin Health Check: data fetcher (step 1 of the pipeline).

Question: if I hold a Solana stablecoin other than USDC/USDT, can I get my dollar back?
To answer it, this script collects four kinds of data for every stablecoin that has a Solana version:

  Step 1  Which stablecoins exist on Solana            CoinGecko coin list
  Step 2  Did the price stay at its target?            CoinGecko daily prices (+ exchange rates for non-USD coins)
  Step 3  Is there money on Solana to sell into?       CoinGecko pools, then each pool's two sides
  Step 4  Who holds the coin?                          CoinGecko holder count and top 40 holders
  Step 5  How much exists on Solana?                   Solana RPC token supply
  Step 6  What would a real sale return?               Jupiter quotes for a $100 sale and the largest wallet

Everything is saved to stablecoins.duckdb with a fetched_at time, so each run adds a new batch
and the SQL always reads the latest one. The grading itself happens later, in SQL and app.py.

Run:    python fetch.py        (needs COINGECKO_API_KEY in .env)
Output: stablecoins.duckdb     (tables listed at the bottom of this file)
"""

import os
import time
from datetime import datetime, timezone

import duckdb
import pandas as pd
import requests
from dotenv import load_dotenv

load_dotenv()
CG_KEY = os.getenv("COINGECKO_API_KEY", "").strip()
# "pro" for the hackathon Analyst key, "demo" for a free Demo key
CG_PLAN = os.getenv("COINGECKO_PLAN", "pro").strip().lower()
DB_PATH = "stablecoins.duckdb"

if CG_PLAN == "demo":
    CG_BASE = "https://api.coingecko.com/api/v3"
    CG_HEADER = "x-cg-demo-api-key"
else:
    CG_BASE = "https://pro-api.coingecko.com/api/v3"
    CG_HEADER = "x-cg-pro-api-key"
SOLANA_RPC = "https://api.mainnet-beta.solana.com"

# Jupiter finds the best route across all Solana DEXes. We only ask for quotes; nothing is traded.
JUP_KEY = os.getenv("JUPITER_API_KEY", "").strip()
JUP_QUOTE = ("https://api.jup.ag/swap/v1/quote" if JUP_KEY
             else "https://lite-api.jup.ag/swap/v1/quote")
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT_MINT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
NO_ROUTE_CODES = {"COULD_NOT_FIND_ANY_ROUTE", "NO_ROUTES_FOUND", "ROUTE_NOT_FOUND",
                  "TOKEN_NOT_TRADABLE", "NOT_TRADABLE"}

# No market-cap cut-off: coins that already lost their peg must stay in, or the results would only
# show survivors. Any filtering happens later in SQL, where it is visible.
MIN_MARKET_CAP = 0
# Wait between calls so we stay under CoinGecko's rate limit.
PAUSE = 2.1 if CG_PLAN == "demo" else 0.3

NOW = datetime.now(timezone.utc)
N_ALL_STABLECOINS = None  # set by fetch_stablecoins()


def cg(path, **params):
    """Ask one CoinGecko endpoint and return its answer. Every CoinGecko request goes through here."""
    r = requests.get(
        f"{CG_BASE}{path}",
        params=params,
        headers={CG_HEADER: CG_KEY},
        timeout=30,
    )
    time.sleep(PAUSE)  # pause even when the call fails
    if r.status_code in (400, 401, 403):
        print(f"CoinGecko refused the key (status {r.status_code}, plan='{CG_PLAN}'). "
              "If this is a free Demo key, set COINGECKO_PLAN=demo in .env.", flush=True)
    r.raise_for_status()
    return r.json()


# ---------- Helper: is an address a person's wallet or a program (pool, vault)? ----------
# Logic: a normal wallet address is a public key, which is always a point on the ed25519 curve.
# An address controlled by a program (a DEX pool, a lending vault) is deliberately chosen OFF the curve,
# so no private key exists for it. Checking the curve tells the two apart without any network call.
# Why it matters: a pool in the top-holder list is the market itself, not a holder who could sell.

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_P = 2 ** 255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P


def _b58decode(s):
    n = 0
    for ch in s:
        n = n * 58 + _B58.index(ch)
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n else b""
    return b"\x00" * (len(s) - len(s.lstrip("1"))) + raw


def is_program_controlled(address):
    """True = program-controlled (off the curve), False = normal wallet, None = not a valid address."""
    try:
        b = _b58decode(str(address))
    except ValueError:
        return None
    if len(b) != 32:
        return None
    y = (int.from_bytes(b, "little") & ((1 << 255) - 1)) % _P
    x2 = (y * y - 1) * pow((_D * y * y + 1) % _P, _P - 2, _P) % _P
    on_curve = x2 == 0 or pow(x2, (_P - 1) // 2, _P) == 1
    return not on_curve


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------- Step 1: which stablecoins exist on Solana ----------
# Logic: take every coin in CoinGecko's "stablecoins" category, then keep the ones that list a
# Solana address (mint). The total count is kept for the top of the funnel in the app.

def fetch_stablecoins():
    print("Step 1/6: stablecoin list ...", flush=True)
    markets = []
    page = 0
    while True:                       # page until CoinGecko returns a short page
        page += 1
        batch = cg("/coins/markets", vs_currency="usd", category="stablecoins",
                   per_page=250, page=page)
        markets += batch
        if len(batch) < 250:
            break
    global N_ALL_STABLECOINS
    N_ALL_STABLECOINS = len(markets)  # used for the top of the funnel

    # Map coin id -> Solana mint, using the full coin list with platforms
    coin_list = cg("/coins/list", include_platform="true")
    solana_mint = {c["id"]: c["platforms"].get("solana") for c in coin_list
                   if c.get("platforms", {}).get("solana")}

    rows = []
    for m in markets:
        mint = solana_mint.get(m["id"])
        if mint and (m.get("market_cap") or 0) >= MIN_MARKET_CAP:
            rows.append({
                "id": m["id"],
                "symbol": m["symbol"].upper(),
                "name": m["name"],
                "mint": mint,
                "market_cap_usd": m.get("market_cap"),
                "price_usd": m.get("current_price"),
                "fetched_at": NOW,
            })
    return pd.DataFrame(rows)


# ---------- Step 2: did the price stay at its target? ----------
# Logic: one year of daily prices and daily trading volume per coin. The price shows whether the coin
# held its peg; the volume shows whether that price can be trusted (a coin nobody trades keeps an
# old price). Both cover all markets and chains, not only Solana.

def fetch_price_history(coins):
    print("Step 2/6: price history ...", flush=True)
    rows = []
    for _, c in coins.iterrows():
        try:
            data = cg(f"/coins/{c['id']}/market_chart",
                      vs_currency="usd", days=365, interval="daily")
        except requests.RequestException as e:
            print("  price history failed:", c["id"], e)
            continue
        volumes = {datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date(): v
                   for ms, v in data.get("total_volumes", [])}
        for ms, price in data.get("prices", []):
            day = datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()
            rows.append({
                "id": c["id"],
                "date": day,
                "price_usd": price,
                "volume_usd": volumes.get(day),
            })
    df = pd.DataFrame(rows)
    # The latest day can appear twice; keep the last value
    return df.drop_duplicates(["id", "date"], keep="last")


# ---------- Step 2b: exchange rates, so a euro coin is compared with the euro, not with $1 ----------
# Logic: CoinGecko prices bitcoin in every currency. Bitcoin's USD price divided by its price in
# currency X gives how many dollars one unit of X was worth that day.

FX_CURRENCIES = ["eur", "gbp", "chf", "aud", "jpy", "idr", "try", "sgd",
                 "brl", "cad", "ngn", "mxn", "myr", "zar"]


def fetch_fx_rates():
    print("Step 2b/6: exchange rates ...", flush=True)

    def btc_prices(vs):
        data = cg("/coins/bitcoin/market_chart", vs_currency=vs, days=365, interval="daily")
        out = {}
        for ms, price in data.get("prices", []):
            out[datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()] = price
        return out

    try:
        btc_usd = btc_prices("usd")
    except requests.RequestException as e:
        print("  exchange rates failed:", e)
        return pd.DataFrame()
    rows = []
    for cur in FX_CURRENCIES:
        try:
            btc_x = btc_prices(cur)
        except requests.RequestException as e:
            print("  exchange rate failed:", cur, e)
            continue
        for day, p in btc_x.items():
            if day in btc_usd and p:
                rows.append({"currency": cur.upper(), "date": day, "usd_per_unit": btc_usd[day] / p})
    return pd.DataFrame(rows)


# ---------- Step 3: is there money on Solana to sell into? ----------
# Logic: a pool holds two coins. When you sell coin A, you can only take the OTHER coin out of the pool,
# so the useful number is the value of the other side, not the pool's total.
# CoinGecko gives us each coin's pools first, and each pool's two sides from a second endpoint.

def pool_composition(addresses):
    """USD value of each side of each pool, asked 30 pools at a time."""
    out = {}
    for i in range(0, len(addresses), 30):
        chunk = addresses[i:i + 30]
        try:
            data = cg(f"/onchain/networks/solana/pools/multi/{','.join(chunk)}",
                      include_composition="true")
        except requests.RequestException as e:
            print("  pool composition failed:", e)
            continue
        for p in data.get("data", []):
            a = p.get("attributes", {})
            out[a.get("address")] = (to_float(a.get("base_token_liquidity_usd")),
                                     to_float(a.get("quote_token_liquidity_usd")))
    return out


POOLS_PER_PAGE = 20   # CoinGecko returns at most 20 pools per page
MAX_POOL_PAGES = 5    # up to 100 pools per coin. Pools are sorted by volume AND liquidity, so look-alike
                      # pools that report huge liquidity come first and can push real pools off page 1.


def token_pools(mint):
    """All pools of one token, page by page. Returns (pools, status):
    status ok | no_pools | partial (a later page failed: some pools are missing, so exit liquidity is
    understated, which can only make the grade stricter). Raises if the first page fails."""
    pools, seen = [], set()
    for page in range(1, MAX_POOL_PAGES + 1):
        try:
            data = cg(f"/onchain/networks/solana/tokens/{mint}/pools", page=page)
            if page == 1 and not data.get("data"):  # an empty answer is sometimes temporary, so ask once more
                time.sleep(2)
                data = cg(f"/onchain/networks/solana/tokens/{mint}/pools", page=page)
        except requests.RequestException:
            if page == 1:
                raise
            return pools, "partial"
        batch = [p for p in data.get("data", [])
                 if p.get("attributes", {}).get("address") not in seen]
        seen.update(p.get("attributes", {}).get("address") for p in batch)
        pools += batch
        # Stop at a short page, or if a page brought nothing new (then the API ignored the page number)
        if len(data.get("data", [])) < POOLS_PER_PAGE or not batch:
            break
    return pools, ("ok" if pools else "no_pools")


def fetch_pools(coins):
    """Returns (pools, pool_status). pool_status says, per coin, whether the pool data is complete:
    ok (pools found), no_pools (CoinGecko answered: there are none), partial (some pages missing),
    failed (a request failed, so the numbers are unknown). A failed fetch must not look like
    "no pools", or the coin would wrongly Fail."""
    print("Step 3/6: Solana DEX pools ...", flush=True)
    rows = []
    status = {}
    for _, c in coins.iterrows():
        try:
            pools, status[c["id"]] = token_pools(c["mint"])
        except requests.RequestException as e:
            print("  pools failed:", c["id"], e)
            status[c["id"]] = "failed"
            continue
        if not pools:
            print("  no pools returned:", c["id"], flush=True)
        elif len(pools) >= POOLS_PER_PAGE * MAX_POOL_PAGES:
            print(f"  {c['id']}: {len(pools)} pools, the page limit was reached", flush=True)
        our_token = f"solana_{c['mint']}"
        for p in pools:
            a = p.get("attributes", {})
            rel = p.get("relationships", {})
            rows.append({
                "id": c["id"],
                "pool_address": a.get("address"),
                "pool_name": a.get("name"),
                "dex": (rel.get("dex") or {}).get("data", {}).get("id"),
                "reserve_usd": to_float(a.get("reserve_in_usd")),
                "volume_24h_usd": to_float((a.get("volume_usd") or {}).get("h24")),
                "_base_id": (rel.get("base_token") or {}).get("data", {}).get("id"),
                "_quote_id": (rel.get("quote_token") or {}).get("data", {}).get("id"),
                "_our_token": our_token,
            })

    # Now fill in each pool's two sides and keep the side that is not our coin.
    # Also keep WHICH token is on the other side (its mint address): a pool against a worthless token
    # can show millions of dollars on that side, so SQL counts only trusted tokens (sql/03).
    addresses = sorted({r["pool_address"] for r in rows if r["pool_address"]})
    comp = pool_composition(addresses)
    found = 0
    for r in rows:
        in_comp = r["pool_address"] in comp
        base_usd, quote_usd = comp.get(r["pool_address"], (None, None))
        if r["_base_id"] == r["_our_token"]:
            other_side, other_id = quote_usd, r["_quote_id"]
        elif r["_quote_id"] == r["_our_token"]:
            other_side, other_id = base_usd, r["_base_id"]
        else:
            other_side, other_id = None, None
        found += other_side is not None
        if not in_comp:  # the two sides of this pool are unknown, so the coin's total is incomplete
            status[r["id"]] = "failed"
        r.update({"other_mint": other_id.removeprefix("solana_") if other_id else None,
                  "base_token_liquidity_usd": base_usd,
                  "quote_token_liquidity_usd": quote_usd,
                  "other_side_usd": other_side,
                  "fetched_at": NOW})
        for k in ("_base_id", "_quote_id", "_our_token"):
            del r[k]
    print(f"  {len(rows)} pools; other side known for {found}", flush=True)
    if rows and found == 0:  # a data problem we want to notice right away
        print("  WARNING: no pool composition returned - exit liquidity will be empty", flush=True)
    cols = ["id", "pool_address", "pool_name", "dex", "other_mint", "reserve_usd", "base_token_liquidity_usd",
            "quote_token_liquidity_usd", "other_side_usd", "volume_24h_usd", "fetched_at"]
    pool_status = pd.DataFrame([{"id": k, "status": v, "fetched_at": NOW} for k, v in status.items()],
                               columns=["id", "status", "fetched_at"])
    return pd.DataFrame(rows, columns=cols), pool_status


# ---------- Step 4: who holds the coin? ----------
# Logic: the holder count and top-10 share are shown for reference. The top 40 holders, with
# CoinGecko's labels (exchange, protocol, issuer), let us find the largest holder whose identity is
# unknown: the one whose sale could hurt everyone else.

def fetch_holders(coins):
    print("Step 4/6: holders ...", flush=True)
    rows = []
    for _, c in coins.iterrows():
        try:
            data = cg(f"/onchain/networks/solana/tokens/{c['mint']}/info")
        except requests.RequestException as e:
            print("  holders failed:", c["id"], e)
            continue
        holders = data.get("data", {}).get("attributes", {}).get("holders") or {}
        dist = holders.get("distribution_percentage") or {}
        rows.append({
            "id": c["id"],
            "holder_count": holders.get("count"),
            "top10_pct": to_float(dist.get("top_10")),
            "fetched_at": NOW,
        })
    return pd.DataFrame(rows)



def fetch_top_holders(coins):
    print("Step 4b/6: top 40 holders ...", flush=True)
    if CG_PLAN == "demo":
        print("  skipped: top holders need an Analyst key", flush=True)
        return pd.DataFrame()
    rows = []
    for _, c in coins.iterrows():
        try:
            data = cg(f"/onchain/networks/solana/tokens/{c['mint']}/top_holders", holders=40)
        except requests.RequestException as e:
            print("  top holders failed:", c["id"], e)
            continue
        for h in (data.get("data", {}).get("attributes", {}).get("holders") or []):
            rows.append({
                "id": c["id"],
                "rank": h.get("rank"),
                "address": h.get("address"),
                "label": h.get("label"),
                "program_controlled": is_program_controlled(h.get("address")),
                "amount": to_float(h.get("amount")),
                "pct": to_float(h.get("percentage")),
                "value_usd": to_float(h.get("value")),
                "fetched_at": NOW,
            })
    return pd.DataFrame(rows)


# ---------- Step 6: what would a real sale return? (Jupiter quotes) ----------
# Logic: pool sizes do not say how much a sale really returns, so we ask Jupiter directly.
#   Retail test: sell $100 of the coin for USDC. A normal user should get about $100 back.
#   Stress test: take the largest holder that is not labeled and not a program, and check how much
#                of its holding could be sold while losing at most 2% (100%, 50%, 25%, 10%, 1%).

def jupiter_quote(input_mint, output_mint, raw_amount, restrict=True):
    """Ask Jupiter for one quote. Returns (status, amount out, price impact).
    status: OK | NO_ROUTE (no way to sell) | RATE_LIMITED | DATA_UNAVAILABLE"""
    params = {"inputMint": input_mint, "outputMint": output_mint, "amount": str(raw_amount),
              "slippageBps": 50, "restrictIntermediateTokens": "true" if restrict else "false"}
    headers = {"x-api-key": JUP_KEY} if JUP_KEY else {}
    for attempt in range(3):
        try:
            r = requests.get(JUP_QUOTE, params=params, headers=headers, timeout=30)
        except requests.RequestException:
            time.sleep(2)
            continue
        time.sleep(1.1)  # stay under the public rate limit
        if r.status_code == 429:
            time.sleep(5)
            continue
        try:
            body = r.json()
        except ValueError:
            return "DATA_UNAVAILABLE", None, None
        if r.ok and "outAmount" in body:
            return "OK", int(body["outAmount"]), to_float(body.get("priceImpactPct"))
        code = str(body.get("errorCode") or "")
        text = str(body.get("error") or "").lower()
        if code in NO_ROUTE_CODES or "route" in text or "not tradable" in text:
            return "NO_ROUTE", None, None
        return "DATA_UNAVAILABLE", None, None
    return "RATE_LIMITED", None, None


def quote_any(input_mint, output_mint, raw_amount):
    """If the normal route finds nothing, try again with any route, so that "no route" really
    means the coin cannot be sold, not that our setting was too strict."""
    status, out, impact = jupiter_quote(input_mint, output_mint, raw_amount, restrict=True)
    if status != "NO_ROUTE":
        return status, out, impact, ("restricted" if status == "OK" else None)
    status, out, impact = jupiter_quote(input_mint, output_mint, raw_amount, restrict=False)
    return status, out, impact, ("any" if status == "OK" else None)


EXIT_FRACTIONS = [1.0, 0.5, 0.25, 0.1, 0.01]   # shares of the whale's holding to try, largest first
EXIT_MAX_LOSS = 0.02                              # "within 2%": the usual depth yardstick


RETAIL_USD = 100   # a typical small sale, in USD


def whale_exit(mint, out_mint, tokens, dec, ref_price):
    """Try the whole holding, then half, a quarter, ... and stop at the first size that loses at most 2%
    against the $100 sale's price. Comparing with that price means a coin that is already off its peg
    is not counted twice."""
    res = {"status": None, "full_impact": None, "exit_fraction_2pct": None, "impact_at_fraction": None}
    for frac in EXIT_FRACTIONS:
        size = tokens * frac
        status, out, _, _ = quote_any(mint, out_mint, int(size * 10 ** dec))
        if status in ("RATE_LIMITED", "DATA_UNAVAILABLE"):
            res["status"] = status
            return res
        if status == "NO_ROUTE":
            continue                                  # too big to route: try a smaller share
        impact = 1 - ((out / 1e6) / size) / ref_price
        if frac == 1.0:
            res["full_impact"] = impact
        if impact <= EXIT_MAX_LOSS:
            res.update(status="OK", exit_fraction_2pct=frac, impact_at_fraction=impact)
            return res
    res["status"] = "NO_FILL_2PCT"
    return res


def fetch_whale_quotes(coins, top_holders, supply, fetched_at=None):
    """Run the retail test and the stress test for every coin (USDC itself is sold for USDT)."""
    print("Step 6/6: retail and stress-test quotes (Jupiter) ...", flush=True)
    if supply.empty:
        print("  skipped: needs on-chain supply (decimals)", flush=True)
        return pd.DataFrame()
    decimals = dict(zip(supply["id"], supply["decimals"]))
    rows = []
    for _, c in coins.iterrows():
        row = {"id": c["id"], "output_symbol": None,
               "retail_tokens": None, "retail_usdc_out": None, "retail_status": None, "retail_route": None,
               "ref_price": None,
               "holder_address": None, "holder_tokens": None, "holder_value_usd": None, "holder_pct": None,
               "full_impact": None, "exit_fraction_2pct": None, "impact_at_fraction": None, "status": None,
               "fetched_at": fetched_at or NOW}
        dec = decimals.get(c["id"])
        price = c.get("price_usd")
        out_mint, out_symbol = (USDT_MINT, "USDT") if c["mint"] == USDC_MINT else (USDC_MINT, "USDC")
        row["output_symbol"] = out_symbol

        # Retail test: $100 worth of the coin = 100 / price tokens
        if dec is None or pd.isna(dec) or price is None or pd.isna(price) or price <= 0:
            row["retail_status"] = "DATA_UNAVAILABLE"
        else:
            tokens = RETAIL_USD / float(price)
            r_status, r_out, _, r_route = quote_any(c["mint"], out_mint, int(tokens * 10 ** int(dec)))
            row["retail_tokens"] = tokens
            row["retail_status"] = r_status
            row["retail_route"] = r_route
            if r_status == "OK":
                row["retail_usdc_out"] = r_out / 1e6          # USDC and USDT have 6 decimals
                row["ref_price"] = row["retail_usdc_out"] / tokens

        # Stress test: drop labeled holders and programs, take the largest wallet left
        h = top_holders[top_holders["id"] == c["id"]] if not top_holders.empty else top_holders
        if h.empty:
            row["status"] = "DATA_UNAVAILABLE"
        else:
            program = (h["program_controlled"] if "program_controlled" in h.columns
                       else h["address"].map(is_program_controlled))
            unknown = h[(h["label"].isna() | (h["label"].astype(str).str.strip() == ""))
                        & (program.fillna(False) == False)]  # noqa: E712
            if unknown.empty:
                row["status"] = "NO_UNKNOWN_HOLDER"
            elif row["retail_status"] == "NO_ROUTE":
                row["status"] = "REF_NO_ROUTE"              # cannot even sell $100
            elif row["retail_status"] != "OK":
                row["status"] = row["retail_status"]         # no reference price
            else:
                big = unknown.sort_values("amount", ascending=False).iloc[0]
                row.update(holder_address=big["address"], holder_tokens=big["amount"],
                           holder_value_usd=big["value_usd"], holder_pct=big["pct"])
                row.update(whale_exit(c["mint"], out_mint, float(big["amount"]), int(dec), row["ref_price"]))
        rows.append(row)
        frac = row["exit_fraction_2pct"]
        print(f"  {c['id']}: retail {row['retail_status']}, whale {row['status']}"
              + (f" ({frac:.0%} of the holding within 2%)" if frac else ""), flush=True)
    return pd.DataFrame(rows)


# ---------- Step 5: how much of the coin exists on Solana? ----------
# Logic: Solana's own RPC reports each token's supply and decimals. Supply x price = value on Solana;
# decimals are needed to turn "100 tokens" into the raw amount Jupiter expects.

def fetch_solana_supply(coins):
    print("Step 5/6: Solana on-chain supply ...", flush=True)
    rows = []
    for _, c in coins.iterrows():
        body = {"jsonrpc": "2.0", "id": 1, "method": "getTokenSupply", "params": [c["mint"]]}
        try:
            r = requests.post(SOLANA_RPC, json=body, timeout=30)
            r.raise_for_status()
            value = r.json()["result"]["value"]
        except (requests.RequestException, KeyError) as e:
            print("  solana supply failed:", c["id"], e)
            continue
        rows.append({
            "id": c["id"],
            "mint": c["mint"],
            "supply": float(value["uiAmountString"]),
            "decimals": int(value["decimals"]),
            "fetched_at": NOW,
        })
        time.sleep(PAUSE)
    return pd.DataFrame(rows)


def save(con, name, df, mode):
    """Save one table. "append" adds this run as a new batch (history is kept, SQL reads the latest);
    "replace_ids" overwrites only the coins fetched this run (used for price history)."""
    if df.empty:
        print(f"{name}: no rows this run, table left unchanged")
        return
    con.register("df_view", df)
    # If a new version of this script added a column, rebuild the table so the columns match
    tables = [r[0] for r in con.execute("show tables").fetchall()]
    if name in tables:
        old_cols = [r[0] for r in con.execute(f"describe {name}").fetchall()]
        if old_cols != list(df.columns):
            print(f"{name}: columns changed, rebuilding the table", flush=True)
            con.execute(f"drop table {name}")
        else:
            # A column that was always empty got the type NULL; give it its real type once values arrive
            new_types = {r[0]: r[1] for r in con.execute("describe df_view").fetchall()}
            for col, typ, *_ in con.execute(f"describe {name}").fetchall():
                if typ.strip('"') == "NULL" and new_types[col].strip('"') != "NULL":
                    print(f"{name}.{col}: setting type to {new_types[col]}", flush=True)
                    con.execute(f"alter table {name} alter column {col} type {new_types[col]}")
    con.execute(f"create table if not exists {name} as select * from df_view where false")
    if mode == "replace_ids":
        con.execute(f"delete from {name} where id in (select distinct id from df_view)")
    con.execute(f"insert into {name} select * from df_view")
    con.unregister("df_view")
    print(f"{name}: {len(df)} rows")


def main():
    # Run the steps in order. Step 6 runs last because it needs the holders (step 4) and decimals (step 5).
    print("Starting. Key loaded:", bool(CG_KEY), "| plan:", CG_PLAN, flush=True)
    if not CG_KEY:
        raise SystemExit("COINGECKO_API_KEY is missing. Put it in the .env file.")

    coins = fetch_stablecoins()
    print("Stablecoins on Solana:", len(coins))
    if coins.empty:
        raise SystemExit("No stablecoins found. Check the API key and the category name.")

    con = duckdb.connect(DB_PATH)
    save(con, "stablecoins", coins, mode="append")
    save(con, "price_history", fetch_price_history(coins), mode="replace_ids")
    fx = fetch_fx_rates()
    if not fx.empty:
        con.register("fx_view", fx)
        con.execute("create or replace table fx_rates as select * from fx_view")
        con.unregister("fx_view")
        print(f"fx_rates: {len(fx)} rows")
    pools, pool_status = fetch_pools(coins)
    save(con, "solana_pools", pools, mode="append")
    save(con, "pool_status", pool_status, mode="append")
    save(con, "holders", fetch_holders(coins), mode="append")
    top_holders = fetch_top_holders(coins)
    save(con, "top_holders", top_holders, mode="append")
    supply = fetch_solana_supply(coins)
    save(con, "solana_supply", supply, mode="append")
    save(con, "whale_quotes", fetch_whale_quotes(coins, top_holders, supply), mode="append")
    meta = pd.DataFrame([{"fetched_at": NOW, "n_stablecoins_all": N_ALL_STABLECOINS,
                          "n_on_solana": len(coins)}])
    save(con, "meta", meta, mode="append")
    con.close()
    print("Done. Data saved to", DB_PATH)


if __name__ == "__main__":
    main()

# Tables in stablecoins.duckdb  ("snapshot" = one batch per run, told apart by fetched_at)
# stablecoins(id, symbol, name, mint, market_cap_usd, price_usd, fetched_at)  snapshot
# price_history(id, date, price_usd, volume_usd)  daily, last 365 days; rows replaced per coin id each run
# solana_pools(id, pool_address, pool_name, dex, other_mint, reserve_usd, base_token_liquidity_usd,
#              quote_token_liquidity_usd, other_side_usd, volume_24h_usd, fetched_at)  snapshot
#   other_side_usd = USD value of the other token in the pool = what you can sell into
#   other_mint = which token that is (sql/03 counts only USDC, USDT and SOL)
# pool_status(id, status, fetched_at)   snapshot; status: ok | no_pools | partial (a later page of pools failed)
#                                        | failed (first page or pool composition failed: liquidity unknown)
# holders(id, holder_count, top10_pct, fetched_at)                            snapshot
# solana_supply(id, mint, supply, decimals, fetched_at)                                 snapshot
# top_holders(id, rank, address, label, program_controlled, amount, pct, value_usd, fetched_at)
#   snapshot, top 40 per coin; program_controlled = address is a PDA (pool, vault, ...), from pure math
# whale_quotes(id, output_symbol, retail_tokens, retail_usdc_out, retail_status, retail_route, ref_price,
#              holder_address, holder_tokens, holder_value_usd, holder_pct, full_impact,
#              exit_fraction_2pct, impact_at_fraction, status, fetched_at)   snapshot
#   retail = selling about $100 of the coin; ref_price = USDC per token from that sale
#   retail_route = restricted (major tokens only) | any (needed any intermediate token)
#   exit_fraction_2pct: largest of 100%/50%/25%/10%/1% of the holding sellable within 2% of ref_price
#   retail_status: OK | NO_ROUTE | RATE_LIMITED | DATA_UNAVAILABLE
#   status (whale): OK | NO_FILL_2PCT | REF_NO_ROUTE | NO_UNKNOWN_HOLDER | RATE_LIMITED | DATA_UNAVAILABLE
# fx_rates(currency, date, usd_per_unit)    daily, last 365 days, replaced each run
# meta(fetched_at, n_stablecoins_all, n_on_solana)                             one row per run
