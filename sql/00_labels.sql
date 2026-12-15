-- Step 0. How should each coin be checked?
-- Logic:
--   1. Start from every Solana stablecoin in CoinGecko's latest list, so no listed coin can silently
--      disappear, and every coin is checked with data from the same run.
--   2. Match it to review.csv (CoinGecko's official labels plus my manual review) by CoinGecko id,
--      not by symbol: different coins can share a symbol, and the id is unique.
--   3. A manual decision wins. Otherwise the official currency label decides: USD -> usd,
--      USD + yield-bearing -> yield, anything else -> non_usd.
--   4. A coin missing from review.csv is marked 'unreviewed' and shown in the "left out" list.
-- Output: one row per coin: id, symbol, treatment, note, currency
with r as (
  select * from read_csv_auto('review.csv', all_varchar = true)
),
s as (
  select id, symbol from stablecoins where fetched_at = (select max(fetched_at) from stablecoins)
),
t as (
  select s.id,
         s.symbol,
         case
           when r.id is null then 'unreviewed'
           when r.your_decision is not null and r.your_decision <> '' then r.your_decision
           when r.official_currency = 'USD' and r.official_type like '%Yield-Bearing%' then 'yield'
           when r.official_currency = 'USD' then 'usd'
           else 'non_usd'
         end as treatment,
         r.note,
         r.currency as manual_currency,
         r.official_currency
  from s
  left join r on r.id = s.id
)
select id, symbol, treatment, note,
       case when treatment in ('usd', 'yield') then 'USD'
            else upper(coalesce(nullif(manual_currency, ''), nullif(official_currency, '')))
       end as currency
from t
