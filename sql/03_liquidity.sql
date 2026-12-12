with new_pool as (
    select id,count(pool_address) as pool_count,sum(reserve_usd) as pool_depth_usd, max(reserve_usd) as top_pool_usd
    from solana_pools
    where fetched_at=(select max(fetched_at) from solana_pools)
    group by id
)
select l.id,coalesce(np.pool_count, 0) as pool_count,coalesce(np.pool_depth_usd, 0) as pool_depth_usd,coalesce(np.top_pool_usd, 0) as top_pool_usd,np.top_pool_usd / nullif(np.pool_depth_usd, 0) as top_pool_share
from labels l
left join new_pool np on np.id=l.id
where l.treatment = 'usd'