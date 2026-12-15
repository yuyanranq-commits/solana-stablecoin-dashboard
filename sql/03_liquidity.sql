-- Step 3. Liquidity on Solana: how much money could you sell into?
-- Logic:
--   1. Use only the latest batch of pools, so old pools are not counted twice.
--   2. Pool depth = both sides of every pool. It looks big but overstates what you can get.
--   3. Exit liquidity = only the OTHER side of each pool: what you can actually receive when you sell.
--   4. Count the other side only when it is a trusted token (USDC, USDT or SOL). A pool against a
--      worthless token can show millions of dollars on that side (CoinGecko values the token at a price
--      nobody pays; such pools usually trade $0 a day), and you cannot cash that out.
--   5. Keep coins with no pools at all, with zeros, because "no pool" is itself the answer.
--      But if the pool data failed to load in this run, exit liquidity is unknown (null -> "No data"),
--      not zero, so a fetch error never turns into a Fail. ('partial' = a later page of pools failed: the
--      total is a little low, which can only make the grade stricter, so it is still used.)
-- Output: one row per graded coin: id, pool_count, pool_depth_usd, top_pool_usd, top_pool_share,
--         exit_liquidity_usd
with trusted(mint) as (
  values ('EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v'),   -- USDC
         ('Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB'),   -- USDT
         ('So11111111111111111111111111111111111111112')     -- SOL (wrapped)
),
new_pool as (
  select id, count(pool_address) as pool_count, sum(reserve_usd) as pool_depth_usd,
         max(reserve_usd) as top_pool_usd,
         sum(case when other_mint in (select mint from trusted) then other_side_usd end) as exit_liquidity_usd
  from solana_pools
  where fetched_at = (select max(fetched_at) from solana_pools)
  group by id
),
st as (
  select id, status from pool_status where fetched_at = (select max(fetched_at) from pool_status)
)
select l.id,
       coalesce(np.pool_count, 0) as pool_count,
       coalesce(np.pool_depth_usd, 0) as pool_depth_usd,
       coalesce(np.top_pool_usd, 0) as top_pool_usd,
       np.top_pool_usd / nullif(np.pool_depth_usd, 0) as top_pool_share,
       case when st.status = 'failed' then null
            else coalesce(np.exit_liquidity_usd, 0) end as exit_liquidity_usd
from labels l
left join new_pool np on np.id = l.id
left join st on st.id = l.id
where l.treatment in ('usd', 'non_usd', 'yield')
