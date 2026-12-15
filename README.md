# Solana Long-Tail Stablecoin Health Check

**Before you hold or accept a Solana stablecoin other than USDC or USDT, check two things: does it hold its peg, and can you actually sell it on Solana?**

- **Live app:** https://solana-stablecoin-health.streamlit.app/
- **Demo video (3 min):** DEMO_VIDEO_URL
- Built for the CoinGecko × Superteam "Long Tail" hackathon (Analytics, Data & Media track), December 2026.

Data by [CoinGecko API](https://www.coingecko.com/en/api).

![Key findings and funnel](docs/1_findings_funnel.png)

## Who it is for

Anyone about to hold, or be paid in, a long-tail stablecoin on Solana: a DAO treasurer choosing where to park funds, a merchant asked to accept a new stablecoin, or a user who received one. Price charts alone say a coin is fine; this app checks whether you could get your dollar back. Pick a coin at the top of the app for a plain-English answer with the reason behind each grade, or scroll down to compare every coin.

## What it found (2026-12-14 snapshot)

- Only **8 of 62** long-tail stablecoins on Solana pass both checks.
- **USDP** stayed close to $1 all year, but on Solana the side you can sell into holds only **$917**; a **$100** sale returned **$54** on 12-13 and found no route on 12-14.
- **USAD**'s pools look like **$1.05M**, but the side you can sell into holds **$28**.
- **EURCV** trades about **$28M a day** across all markets, yet has **no Solana pool**.
- **32 of the 62** trade less than $100K a day anywhere; **20 of the 62** cannot be sold even for $100 through Jupiter.

All counts are out of the 62 long-tail coins checked (64 including the references USDC and USDT). The app shows the current numbers, with the time of the last data refresh at the top of the page; the list above is a dated snapshot.

## Screenshots

![Health table](docs/2_health_table.png)

Each row is one stablecoin, with the price check and the Solana liquidity check graded separately, so you can see exactly why a coin passes, needs a closer look, or fails.

<table>
  <tr>
    <td width="50%"><img src="docs/3_risk_matrix.png" alt="Risk matrix: price check x liquidity on Solana"></td>
    <td width="50%"><img src="docs/4_stress_test.png" alt="Stress test: could the largest unidentified wallet get out?"></td>
  </tr>
  <tr>
    <td><b>Risk matrix</b>: coins that hold $1 but cannot be sold on Solana sit in the top-right cells.</td>
    <td><b>Stress test</b>: how much of the largest unidentified wallet could be sold within 2%.</td>
  </tr>
</table>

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
3. **Liquidity on Solana** (`sql/03_liquidity.sql`). A pool holds two coins, and a seller can only take the other one, so only the other side of each pool counts (exit liquidity). Exit liquidity is the size of what is there to sell into, not an amount you are guaranteed to receive at today's price; for a size-specific check, Jupiter is asked what a real $100 sale returns.
4. **Who holds it** (`sql/04_whales.sql`). CoinGecko provides the top 40 holders and address labels. I also check whether an address is off the Ed25519 curve to identify PDAs. This helps separate program-derived addresses from regular wallets, but does not tell me which program controls them or whether they are pools, vaults or escrows. The largest unidentified wallet is then tested against Jupiter: how much could it sell within 2% price impact? This is a hypothetical stress test, not a prediction of actual selling. It is shown separately and does not affect the grade.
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
| `findings.md` | Key findings shown at the top of the app |
| `check_key.py`, `check_jupiter.py` | Quick checks that the CoinGecko key and the Jupiter API answer |

## Limitations

- **Not a safety rating.** Reserves, redemption terms and smart-contract risk are not checked. Passing means no exit problem was found in this data, not that a coin is safe.
- **Liquidity is Solana only.** A coin can trade well on other chains; exiting from Solana may require bridging or redeeming with the issuer.
- **Quotes are snapshots.** Jupiter quotes are estimates at fetch time, not executed trades. Some pools may not be supported by Jupiter because of token restrictions or routing limits; when Jupiter finds no route, the coin fails the liquidity check, because a Solana user could not sell it through Jupiter at that moment.
- **Exit liquidity does not account for slippage.** The value of the other side of a pool may overstate how much a seller can actually receive. Jupiter quotes provide a separate, size-specific estimate for a $100 sale and for the largest wallet's sale.
- **Holder labels are CoinGecko beta data.** Off-curve addresses are treated as likely program-derived addresses (PDAs), but their controlling program and actual purpose are not verified. Unidentified holders may include issuers or custodians, not just individual wallets. The whale stress test is shown separately and does not affect the grade.
- **Price and volume cover all markets, not only Solana.** A coin can look stable overall while its Solana pools trade at a different price.
- **Daily prices.** The price check uses one price per day, so a depeg that starts and recovers within a single day can be missed.
- **Coin types partly come from a manual review.** Which coins count as USD, other-currency or yield-bearing, and which are left out, starts from CoinGecko's categories and is then reviewed by hand; every decision and its reason is in `review.csv`.
- **Thresholds are research-defined.** The cut-offs (1% / 5% of days, $1M / $100K exit liquidity, $98 for a $100 sale) are judgment calls, not industry standards. They sit at the top of `app.py`, so anyone can change them and see how the results move.
- **Data gaps.** CoinGecko occasionally returns no pools for a coin in a particular fetch. That snapshot then shows no exit liquidity and a liquidity Fail for the coin, which does not necessarily mean the coin has no liquidity; the result may change at the next refresh.
