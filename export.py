"""
Copy the data tables from stablecoins.duckdb to snapshot/<table>.parquet (step 2 of the pipeline).

Logic: the website runs on Streamlit's server and cannot see the database on my computer, so the tables
are exported as parquet files and stored in the repository. The app reads them, so anyone can open the
dashboard without an API key, and the SQL in sql/ runs the same way on the database and on the snapshot.

Run:  python export.py   (after fetch.py)
"""
import os

import duckdb

DB_PATH = "stablecoins.duckdb"
OUT_DIR = "snapshot"

REQUIRED = ["stablecoins", "price_history", "solana_pools", "holders",
            "solana_supply", "meta"]
# labels is rebuilt from review.csv by sql/00_labels.sql, so it is not exported
SKIP = {"labels"}


def main():
    os.makedirs(OUT_DIR, exist_ok=True)
    con = duckdb.connect(DB_PATH, read_only=True)
    # Base tables only: views made from sql/ (peg, health, ...) are rebuilt by the app
    tables = [r[0] for r in con.sql(
        "select table_name from information_schema.tables where table_type = 'BASE TABLE'").fetchall()]

    missing = [t for t in REQUIRED if t not in tables]
    if missing:
        raise SystemExit(f"Missing tables: {missing}. Run fetch.py first.")

    for t in tables:
        if t in SKIP:
            continue
        path = os.path.join(OUT_DIR, f"{t}.parquet")
        con.execute(f"copy {t} to '{path}' (format parquet)")
        n = con.sql(f"select count(*) from {t}").fetchall()[0][0]
        print(f"{t}: {n} rows -> {path}")
    con.close()


if __name__ == "__main__":
    main()
