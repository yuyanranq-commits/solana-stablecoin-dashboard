"""
Build review.csv: CoinGecko's official labels for every coin, ready for a manual check.

Logic: CoinGecko's categories say which currency a coin is pegged to ("EUR Stablecoin") and its type
("Yield-Bearing Stablecoin"), but not for every coin, and not always correctly. This script collects the
official labels and flags the coins that need a human decision (no label, two labels, a "USD" coin whose
price is far from $1). The decisions go into the your_decision column of review.csv.

Run:    python labels.py   (after fetch.py; writes review_new.csv if review.csv already exists)
Output: table coin_categories in stablecoins.duckdb, and review.csv
"""
import os
import re

import duckdb
import pandas as pd

from fetch import cg, DB_PATH

# Categories like "USD Stablecoin", "EUR Stablecoin" say which currency a coin is pegged to
CURRENCY_LABEL = re.compile(r"^([A-Z]{3}) Stablecoin$")
SKIP = {"stablecoins"}  # every coin in our list is already in this one


def fetch_categories(our_ids):
    """Return (id, category_id, category_name) for each stablecoin-related category a coin is in."""
    all_cats = cg("/coins/categories/list")
    cats = [c for c in all_cats
            if "stablecoin" in c["name"].lower() and c["category_id"] not in SKIP]
    print(f"Stablecoin-related categories on CoinGecko: {len(cats)}", flush=True)

    rows = []
    for c in cats:
        page = 1
        while True:
            batch = cg("/coins/markets", vs_currency="usd", category=c["category_id"],
                       per_page=250, page=page)
            for m in batch:
                if m["id"] in our_ids:
                    rows.append({"id": m["id"], "category_id": c["category_id"],
                                 "category_name": c["name"]})
            if len(batch) < 250:
                break
            page += 1
    return pd.DataFrame(rows, columns=["id", "category_id", "category_name"])


def build_review(coins, cats):
    """
    coins: id, symbol, price_usd     cats: id, category_name
    One row per coin with the official labels and a flag saying what to check.
    """
    rows = []
    for _, c in coins.iterrows():
        names = sorted(cats.loc[cats["id"] == c["id"], "category_name"])
        currencies = [CURRENCY_LABEL.match(n).group(1) for n in names if CURRENCY_LABEL.match(n)]
        types = [n for n in names if not CURRENCY_LABEL.match(n)]
        price = c["price_usd"]

        if not currencies:
            flag = "CHECK: no currency label"
        elif len(currencies) > 1:
            flag = "CHECK: more than one currency label"
        elif currencies[0] == "USD" and (price is None or not 0.98 <= price <= 1.02):
            flag = "CHECK: USD label but price not near 1"
        else:
            flag = "ok"

        rows.append({
            "id": c["id"],  # sql/00_labels.sql matches on this: symbols are not unique
            "symbol": c["symbol"],
            "price_usd": price,
            "official_currency": ", ".join(currencies),
            "official_type": ", ".join(types),
            "flag": flag,
            "your_decision": "",
            "url": f"https://www.coingecko.com/en/coins/{c['id']}",
        })
    df = pd.DataFrame(rows)
    # Rows to check come first, grouped by reason
    df["is_ok"] = df["flag"] == "ok"
    df = df.sort_values(["is_ok", "flag", "symbol"]).drop(columns="is_ok")
    return df


def main():
    con = duckdb.connect(DB_PATH)
    coins = con.sql("""
        select id,
               arg_max(symbol, fetched_at) as symbol,
               arg_max(price_usd, fetched_at) as price_usd
        from stablecoins
        group by id
    """).df()

    cats = fetch_categories(set(coins["id"]))
    con.register("cats_view", cats)
    con.execute("create or replace table coin_categories as select * from cats_view")
    con.unregister("cats_view")
    con.close()
    print(f"coin_categories: {len(cats)} rows", flush=True)

    review = build_review(coins, cats)
    # Never overwrite the manual review: write a new file if review.csv already exists
    out = "review_new.csv" if os.path.exists("review.csv") else "review.csv"
    review.to_csv(out, index=False, encoding="utf-8-sig")

    # Coverage: how many of our coins CoinGecko's categories actually describe
    n = len(review)
    any_cat = ((review["official_currency"] != "") | (review["official_type"] != "")).sum()
    has_currency = (review["official_currency"] != "").sum()
    print(f"Coverage: {any_cat}/{n} coins in at least one stablecoin category, "
          f"{has_currency}/{n} with a currency label, {n - any_cat}/{n} with none")
    print(review["flag"].value_counts().to_string())
    print(f"Saved {out}")


if __name__ == "__main__":
    main()
