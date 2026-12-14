-- Step 3. Liquidity on Solana: how much money could you sell into?
-- Logic:
--   1. Use only the latest batch of pools, so old pools are not counted twice.
--   2. Pool depth = both sides of every pool. It looks big but overstates what you can get.
--   3. Exit liquidity = only the OTHER side of each pool: what you can actually receive when you sell.
--   4. Keep coins with no pools at all, with zeros, because "no pool" is itself the answer.
-- Output: one row per graded coin: id, pool_count, pool_depth_usd, top_pool_usd, top_pool_share,
--         exit_liquidity_usd
with new_pool as (
  select id, count(pool_address) as pool_count, sum(reserve_usd) as pool_depth_usd,
         max(reserve_usd) as top_pool_usd, sum(other_side_usd) as exit_liquidity_usd
  from solana_pools
  where fetched_at = (select max(fetched_at) from solana_pools)
  group by id
)
select l.id,
       coalesce(np.pool_count, 0) as pool_count,
       coalesce(np.pool_depth_usd, 0) as pool_depth_usd,
       coalesce(np.top_pool_usd, 0) as top_pool_usd,
       np.top_pool_usd / nullif(np.pool_depth_usd, 0) as top_pool_share,
       coalesce(np.exit_liquidity_usd, 0) as exit_liquidity_usd
from labels l left join new_pool np on np.id = l.id
where l.treatment in ('usd', 'non_usd', 'yield')
