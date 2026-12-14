-- Step 1. Price check for USD and non-USD coins: did the price stay at its target?
-- Logic:
--   1. Target = $1 for USD coins, and that day's exchange rate for other currencies
--      (a euro coin should be worth one euro, not one dollar).
--   2. Deviation = price / target - 1. A ratio, not a difference, so a coin worth $0.18 is judged as fairly
--      as a coin worth $1.
--   3. Count the days more than 0.5% away from the target, and divide by all days with a target.
--   4. Also keep the median daily volume of the last 90 days: if almost nobody trades the coin,
--      its price cannot be trusted (app.py marks it "Thin trading").
-- Output: one row per coin, same columns as Step 5 so the two can be stacked.
with d as (
  select l.id, l.symbol, l.currency, p.date, p.price_usd, p.volume_usd,
         case when l.currency = 'USD' then 1 else f.usd_per_unit end as target
  from labels l
  join price_history p on p.id = l.id
  left join fx_rates f on f.currency = l.currency and f.date = p.date
  where l.treatment in ('usd', 'non_usd')
)
select id, symbol, currency, 'peg' as check_type,
       count(target) as days,
       count(case when abs(price_usd / target - 1) > 0.005 then 1 end) as offpeg_days,
       count(case when abs(price_usd / target - 1) > 0.005 then 1 end) / nullif(count(target), 0) as offpeg_rate,
       max(abs(price_usd / target - 1)) as max_dev,
       median(case when date > (select max(date) from price_history) - interval 90 day then volume_usd end) as median_volume_90d
from d
group by id, symbol, currency
