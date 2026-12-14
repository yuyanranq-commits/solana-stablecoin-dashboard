-- Step 6. One health row per coin: everything the app needs to grade it.
-- Logic:
--   1. Stack the two price checks (Step 1 for USD and non-USD coins, Step 5 for yield coins).
--   2. Join liquidity (Step 3) and holders and quotes (Step 4).
--   3. Add the latest holder count, supply on Solana, and value on Solana = supply x price.
-- Output: one row per graded coin. The grades themselves (Pass / Watch / Fail) are set in app.py.
with h as (select * from holders where fetched_at = (select max(fetched_at) from holders)),
     s as (select * from solana_supply where fetched_at = (select max(fetched_at) from solana_supply)),
     c as (select * from stablecoins where fetched_at = (select max(fetched_at) from stablecoins)),
     pc as (select * from peg union all select * from drawdown)
select pc.id, pc.symbol, c.name, c.mint, pc.currency, pc.check_type, pc.days, pc.offpeg_rate, pc.max_dev,
       pc.median_volume_90d, q.pool_count, q.pool_depth_usd, q.top_pool_share, q.exit_liquidity_usd,
       h.holder_count, h.top10_pct, w.n_holders_returned, w.labeled_pct, w.program_pct, w.largest_unknown_pct,
       w.largest_unknown_usd, w.unknown_top10_pct, w.retail_usdc_out, w.retail_status, w.exit_fraction_2pct, w.full_impact, w.exit_status,
       s.supply as solana_supply, s.supply * c.price_usd as solana_value_usd
from pc
join liquidity q on q.id = pc.id
join whales w on w.id = pc.id
left join h on h.id = pc.id
left join s on s.id = pc.id
left join c on c.id = pc.id
