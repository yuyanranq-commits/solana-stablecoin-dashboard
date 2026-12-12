
with usd as (
  select l.id,l.symbol,
       count(p.price_usd) as days,
       count(case when abs(price_usd-1)>0.005 then 1 end) as offpeg_days,
       max(abs(price_usd-1)) as max_dev,
       median(case when p.date > (select max(date) from price_history) - interval 90 day then p.volume_usd end) as median_volume_90d
  from labels l
  left join price_history p on l.id = p.id
  where l.treatment='usd'
  group by l.id, l.symbol
)
select id,symbol,days,offpeg_days,
       offpeg_days/nullif(days, 0) as offpeg_rate,max_dev,median_volume_90d
from usd
order by offpeg_rate desc
