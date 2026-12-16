# Solana Long-Tail Stablecoin Health Check

**Before you hold or accept a Solana stablecoin other than USDC or USDT, check two things: does it hold its peg, and can you actually sell it on Solana?**

- **Live app:** https://solana-stablecoin-health.streamlit.app/
- **Demo video (3 min):** https://youtu.be/p8wVhWoE5vo
- Built for the CoinGecko × Superteam "Long Tail" hackathon (Analytics, Data & Media track), December 2026.

Data by [CoinGecko API](https://www.coingecko.com/en/api).

![Key findings and funnel](docs/1_findings_funnel.png)

## Who it is for

Anyone about to hold, or be paid in, a long-tail stablecoin on Solana: a DAO treasurer choosing where to park funds, a merchant asked to accept a new stablecoin, or a user who received one. Price charts alone say a coin is fine; this app checks whether you could get your dollar back. Pick a coin at the top of the app for a plain-English answer with the reason behind each grade, or scroll down to compare every coin.

## What it found (2026-12-15 snapshot)

- Only **7 of 62** long-tail stablecoins on Solana pass both checks.
- **Pools against worthless tokens look like liquidity.** **USDS**'s pools add up to **$31.5M**, but **$30.7M** of that is one pool against an unknown token that traded **$0** that day; against USDC, USDT or SOL there is only **$402K**. Even USDT has a "USDC / USDT" pool showing **$5.7B** whose "USDC" is a look-alike token, so tokens are matched by address, never by name.
- **USDP** never moved more than 0.8% from $1 all year, but on Solana the side you can sell into holds only **$917**, and a **$100** sale through Jupiter returned **$34**.
- **USAD**'s pools look like **$1.05M**, but the side you can sell into holds **$28**.
- **EURCV** trades about **$28M a day** across all markets, yet has **no Solana pool**.
- **32 of the 62** trade less than $100K a day anywhere; **19 of the 62** cannot be sold even for $100 through Jupiter.

All counts are out of the 62 long-tail coins checked (64 including the references USDC and USDT). The app recomputes its key findings from the latest data at every refresh and shows the refresh time at the top of the page; the list above is a dated snapshot.

## Screenshots

![Health table](docs/2_health_table.png)

Each row is one stablecoin, with the price check and the Solana liquidity check graded separately, so you can see exactly why a coin passes, needs a closer look, or fails.

![Heatmap: every coin grouped by its result](docs/3_risk_matrix.png)

**Heatmap**: every coin is a tile, grouped and coloured by its result. The red group, "Holds $1, hard to sell", is the trap a price chart cannot show.

![Stress test: could the biggest unknown holder get out?](docs/4_stress_test.png)

**Stress test**: how much of each coin's biggest unidentified wallet could be sold within 2%, in four plain groups.

## How it works

```
CoinGecko API, Solana RPC, Jupiter
        │  fetch.py      collect the data (every 6 hours via GitHub Actions)
        ▼
stablecoins.duckdb
        │  export.py     copy the tables to snapshot/*.parquet (committed to the repo)
        ▼
snapshot/*.parquet
        │  app.py        load the snapshot, run sql/00-06 in order, grade, draw the page
        ▼
Streamlit app
```

1. **Which coins.** Every coin in CoinGecko's stablecoin category that lists a Solana address. No market-cap cut-off, so coins that already lost their peg stay in (no survivorship bias). Each coin's treatment (USD, other currency, yield-bearing, or left out with a reason) comes from CoinGecko's official categories plus a manual review in `review.csv`. A newly listed coin that has not been reviewed is shown as "not reviewed yet", never dropped silently.
2. **Price check** (`sql/01_peg.sql`, `sql/05_drawdown.sql`). Share of days in the last year more than 0.5% away from the target. The target is $1 for USD coins and that day's exchange rate for other currencies; yield-bearing coins are compared with their own previous high, since they are meant to rise.
3. **Liquidity on Solana** (`sql/03_liquidity.sql`). A pool holds two coins, and a seller can only take the other one, so only the other side of each pool counts (exit liquidity). And only when that other side is USDC, USDT or SOL: some pools pair a coin with a worthless token that CoinGecko values at millions of dollars (USDS / #BTB showed $30.7M on that side while trading $0 a day), and nobody can cash that out. Exit liquidity is the size of what is there to sell into, not an amount you are guaranteed to receive at today's price; for a size-specific check, Jupiter is asked what a real $100 sale returns.
4. **Who holds it** (`sql/04_whales.sql`). CoinGecko's top 40 holders are split into labeled holders, program-controlled addresses (program-derived addresses, PDAs, which lie off the ed25519 curve: no private key exists for them, so only a program can move their tokens; this is a heuristic on the address itself, and which program it is, a pool or a vault, is not verified) and unidentified wallets. The largest unidentified wallet gets a stress test: how much of it Jupiter could sell within 2%. It tests a hypothetical sale and does not predict that anyone will sell; it is shown, not graded (see Limitations).
5. **One row per coin** (`sql/06_health.sql`), then `app.py` assigns the grades.

## Grades and thresholds

| Check | Pass | Watch | Fail | Not graded |
|---|---|---|---|---|
| Price: share of off-target days (> 0.5% away) | under 1% | 1-5% | over 5% | **Thin trading**: 90-day median daily volume (all markets, not only Solana) under $100K. **Too new**: under 30 days of prices |
| Liquidity on Solana: exit liquidity | $1M or more | $100K-$1M | under $100K, or a $100 sale returns under $98, or Jupiter finds no route | |

Liquidity passes only when both hold: exit liquidity of $1M or more **and** a $100 Jupiter sale that returns at least $98. If either condition fails, liquidity fails; if the quote could not be fetched, liquidity is at most Watch.

A coin passes when both checks are Pass. Why these numbers:

- **0.5% band**: USDC and USDT never moved more than about 0.25% from $1 over the year, so 0.5% leaves room for normal noise.
- **$100K daily volume**: the three-month median daily value traded that S&P's digital asset indices have long required for eligibility. It is used here as an independent research threshold, not to replicate S&P's current methodology. Below it, a price is often a stale quote.
- **2% / $98**: the usual market-depth yardstick (how much can be sold while moving the price at most 2%).
- **1% / 5% of days, $1M / $100K exit liquidity**: research-defined cut-offs for this project. They live at the top of `app.py`, so anyone can change them and see how the results move.

## How the CoinGecko API is used

| Endpoint | Used for |
|---|---|
| `/coins/markets?category=stablecoins` | The full stablecoin list, price, market cap (top of the funnel) |
| `/coins/list?include_platform=true` | Each coin's Solana mint address |
| `/coins/{id}/market_chart?days=365&interval=daily` | Daily price and trading volume for the price check |
| `/coins/bitcoin/market_chart?vs_currency=eur, gbp, ...` | Daily exchange rates for non-USD coins (bitcoin in USD ÷ bitcoin in that currency) |
| `/onchain/networks/solana/tokens/{mint}/pools` | Each coin's Solana DEX pools and which side the coin is on |
| `/onchain/networks/solana/pools/multi/{addresses}?include_composition=true` | The USD value of each side of each pool (exit liquidity) |
| `/onchain/networks/solana/tokens/{mint}/info` | Holder count and top-10 share |
| `/onchain/networks/solana/tokens/{mint}/top_holders?holders=40` | Top 40 holders with CoinGecko's address labels |
| `/coins/categories/list` and `/coins/markets?category=...` | Official currency and type labels (`labels.py`, builds `review.csv`) |

## How Solana is used

- **Solana DEX pools** (through CoinGecko's on-chain API): exit liquidity is measured on Solana only.
- **Solana RPC** `getTokenSupply`: each token's supply and decimals on Solana (value on Solana = supply × price).
- **Jupiter quote API** (Solana's main swap router): what a $100 sale returns, and how much of the largest unidentified wallet could be sold within 2%. Only quotes are requested; nothing is traded.
- **Solana address math**: program-derived addresses (used for pools, vaults, escrows) lie off the ed25519 curve, so no private key exists for them. This heuristic separates them from personal wallets without any extra API call; it does not verify which program owns the account.

## Run it yourself

```bash
git clone https://github.com/yuyanranq-commits/solana-stablecoin-dashboard.git
cd solana-stablecoin-dashboard
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m streamlit run app.py       # reads the committed snapshot: no API key needed
```

To collect fresh data:

```bash
cp .env.example .env                 # then put your CoinGecko API key in .env
python fetch.py                      # about 15-20 minutes
python export.py
python -m streamlit run app.py
```

`COINGECKO_PLAN=pro` uses the Pro/Analyst endpoint; `demo` works with a free Demo key, but the top-holders step needs a paid key. The GitHub Actions workflow in `.github/workflows/refresh.yml` runs `fetch.py` and `export.py` every 6 hours with the key stored as the repository secret `COINGECKO_API_KEY`.

## Repository layout

| Path | What it is |
|---|---|
| `fetch.py` | Collects all data into `stablecoins.duckdb` |
| `export.py` | Copies the tables to `snapshot/*.parquet` |
| `sql/00-06` | The checks, one step per file |
| `app.py` | Streamlit app: runs the SQL, grades, draws the page |
| `review.csv` | Official CoinGecko labels plus the manual review of each coin |
| `labels.py` | Rebuilds the official labels (writes `review_new.csv`, never overwrites the review) |
| `check_key.py`, `check_jupiter.py` | Quick checks that the CoinGecko key and the Jupiter API answer |

## Limitations

- **Not a safety rating.** Reserves, redemption terms and smart-contract risk are not checked. Passing means no exit problem was found in this data, not that a coin is safe.
- **Liquidity is Solana only.** A coin can trade well on other chains; leaving from Solana then means bridging or redeeming with the issuer.
- **Quotes are snapshots.** Jupiter quotes are estimates at fetch time, not executed trades. Some coins have pools that Jupiter does not route (for example tokens with transfer restrictions); they are graded as Jupiter sees them.
- **Exit liquidity ignores slippage inside a pool.** The other side of a pool is an upper bound; the $100 quote and the stress test add real prices.
- **Holder labels are CoinGecko beta data.** A program-controlled address is a pool, vault or escrow by its address type, not verified which. An unidentified holder is not assumed to be malicious; for large coins it is often the issuer or a custodian, which is why the stress test is not graded.
- **Price and volume cover all markets**, not only Solana.
- **Data gaps.** If a coin's pool data fails to load in a run, its liquidity shows as No data (not Fail) until the next run. `fetch.py` reads up to 100 pools per coin (5 pages of 20). CoinGecko lists pools with the most volume and liquidity first, and look-alike pools report huge liquidity, so reading only the first page missed real pools. A coin with more than 100 pools could still be understated, which can only make its grade stricter, never pass a coin that should fail.
- **Trusted tokens only.** Exit liquidity counts only USDC, USDT and SOL on the other side; pools against other stablecoins are left out, which can understate liquidity for coins that trade mainly against each other.
