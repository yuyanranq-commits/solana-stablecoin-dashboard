"""
Solana Long-Tail Stablecoin Health Check: data fetcher.

Question: beyond USDC/USDT, which stablecoins on Solana are safe to hold?
  - Peg:          how often and how far does the price leave $1?
  - Liquidity:    how much can you sell on Solana DEXes?
  - Concentration: how much do the top 10 wallets hold?

Sources
- CoinGecko API (key in .env): stablecoin list, Solana mint addresses,
  365-day price history, Solana DEX pools, holder data
- Solana RPC (free, no key): on-chain supply of each mint
Run:    python fetch.py
Output: stablecoins.duckdb (tables listed at the bottom of this file)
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

# Keep every coin here and filter in SQL, so the filter is visible and easy to change.
# A high threshold here would drop depegged or dying coins (survivorship bias).
MIN_MARKET_CAP = 0
# Seconds between calls. Demo allows about 30 calls a minute, Analyst far more.
PAUSE = 2.1 if CG_PLAN == "demo" else 0.3

NOW = datetime.now(timezone.utc)
N_ALL_STABLECOINS = None  # set by fetch_stablecoins()


def cg(path, **params):
    """GET a CoinGecko endpoint and return JSON."""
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


def to_float(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


# ---------- 1. Which stablecoins live on Solana ----------

def fetch_stablecoins():
    """Stablecoins from CoinGecko that have a Solana mint address."""
    print("Step 1/5: stablecoin list ...", flush=True)
    markets = []
    for page in (1, 2):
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


# ---------- 2. Peg: daily price history ----------

def fetch_price_history(coins):
    print("Step 2/5: price history ...", flush=True)
    rows = []
    for _, c in coins.iterrows():
        try:
            data = cg(f"/coins/{c['id']}/market_chart",
                      vs_currency="usd", days=365, interval="daily")
        except requests.RequestException as e:
            print("  price history failed:", c["id"], e)
            continue
        # 24h trading volume (all markets) for each day, used to spot thin trading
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


# ---------- 3. Liquidity: top Solana DEX pools for each mint ----------

def fetch_pools(coins):
    print("Step 3/5: Solana DEX pools ...", flush=True)
    rows = []
    for _, c in coins.iterrows():
        try:
            data = cg(f"/onchain/networks/solana/tokens/{c['mint']}/pools")
        except requests.RequestException as e:
            print("  pools failed:", c["id"], e)
            continue
        for p in data.get("data", []):
            a = p.get("attributes", {})
            dex = p.get("relationships", {}).get("dex", {}).get("data", {}).get("id")
            rows.append({
                "id": c["id"],
                "pool_address": a.get("address"),
                "pool_name": a.get("name"),
                "dex": dex,
                "reserve_usd": to_float(a.get("reserve_in_usd")),
                "volume_24h_usd": to_float((a.get("volume_usd") or {}).get("h24")),
                "fetched_at": NOW,
            })
    return pd.DataFrame(rows)


# ---------- 4. Concentration: holder count and top-10 share ----------

def fetch_holders(coins):
    print("Step 4/5: holders ...", flush=True)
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


# ---------- 5. Solana: on-chain supply of each mint ----------

def fetch_solana_supply(coins):
    print("Step 5/5: Solana on-chain supply ...", flush=True)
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
            "fetched_at": NOW,
        })
        time.sleep(PAUSE)
    return pd.DataFrame(rows)


def save(con, name, df, mode):
    """
    Save a DataFrame to a DuckDB table.
    mode = "append":      add rows; snapshot tables keep one batch per run (by fetched_at)
    mode = "replace_ids": replace rows only for the coin ids in this run;
                          coins fetched before but missing now keep their old rows
    """
    if df.empty:
        print(f"{name}: no rows this run, table left unchanged")
        return
    con.register("df_view", df)
    # If the columns changed since the table was created (e.g. a new column), rebuild it
    tables = [r[0] for r in con.execute("show tables").fetchall()]
    if name in tables:
        old_cols = [r[0] for r in con.execute(f"describe {name}").fetchall()]
        if old_cols != list(df.columns):
            print(f"{name}: columns changed, rebuilding the table", flush=True)
            con.execute(f"drop table {name}")
    con.execute(f"create table if not exists {name} as select * from df_view where false")
    if mode == "replace_ids":
        con.execute(f"delete from {name} where id in (select distinct id from df_view)")
    con.execute(f"insert into {name} select * from df_view")
    con.unregister("df_view")
    print(f"{name}: {len(df)} rows")


def main():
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
    save(con, "solana_pools", fetch_pools(coins), mode="append")
    save(con, "holders", fetch_holders(coins), mode="append")
    save(con, "solana_supply", fetch_solana_supply(coins), mode="append")
    meta = pd.DataFrame([{"fetched_at": NOW, "n_stablecoins_all": N_ALL_STABLECOINS,
                          "n_on_solana": len(coins)}])
    save(con, "meta", meta, mode="append")
    con.close()
    print("Done. Data saved to", DB_PATH)


if __name__ == "__main__":
    main()

# Tables in stablecoins.duckdb  (snapshot tables keep one batch per run, by fetched_at)
# stablecoins(id, symbol, name, mint, market_cap_usd, price_usd, fetched_at)  snapshot
# price_history(id, date, price_usd, volume_usd)  daily, last 365 days; rows replaced per coin id each run
# solana_pools(id, pool_address, pool_name, dex, reserve_usd, volume_24h_usd, fetched_at)  snapshot
# holders(id, holder_count, top10_pct, fetched_at)                            snapshot
# solana_supply(id, mint, supply, fetched_at)                                 snapshot
# meta(fetched_at, n_stablecoins_all, n_on_solana)                             one row per run
# Note: the stablecoins category includes non-USD coins (e.g. EUR). Filter them in SQL.
