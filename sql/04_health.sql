with h as (select id,holder_count, top10_pct from holders where fetched_at=(select max(fetched_at) from holders)),
     s as (select id,supply from solana_supply where fetched_at=(select max(fetched_at) from solana_supply)),
     c as (select id, name, mint, price_usd from stablecoins where fetched_at=(select max(fetched_at) from stablecoins))
select p.id, p.symbol, c.name, c.mint, p.days, p.offpeg_rate, p.max_dev, p.median_volume_90d, q.pool_count, q.pool_depth_usd, q.top_pool_share, h.holder_count, h.top10_pct, s.supply as solana_supply, s.supply * c.price_usd as solana_value_usd
from peg p
join liquidity q on p.id=q.id
left join h on p.id=h.id
left join s on p.id=s.id
left join c on p.id=c.id