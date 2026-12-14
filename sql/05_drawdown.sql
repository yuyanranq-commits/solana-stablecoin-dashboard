-- Step 5. Price check for yield-bearing coins: did the price fall below its own previous high?
-- Logic:
--   1. A yield-bearing coin is meant to rise above $1, so comparing it with $1 would be wrong.
--   2. Previous high = the highest price up to that day (a running max over the coin's days).
--   3. Count the days more than 0.5% below the previous high. Flat days count as fine, so yield paid
--      in steps or by adding tokens is not punished.
-- Output: same columns as Step 1, with check_type = 'drawdown'.
with d as (
  select l.id, l.symbol, p.date, p.price_usd, p.volume_usd,
         max(p.price_usd) over (partition by l.id order by p.date
                                rows between unbounded preceding and current row) as previous_high
  from labels l join price_history p on p.id = l.id
  where l.treatment = 'yield'
)
select id, symbol, 'USD' as currency, 'drawdown' as check_type,
       count(*) as days,
       count(case when 1 - price_usd / previous_high > 0.005 then 1 end) as offpeg_days,
       count(case when 1 - price_usd / previous_high > 0.005 then 1 end) / count(*) as offpeg_rate,
       max(1 - price_usd / previous_high) as max_dev,
       median(case when date > (select max(date) from price_history) - interval 90 day then volume_usd end) as median_volume_90d
from d group by id, symbol
