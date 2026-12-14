-- Step 2. Off-target days per month, for the one-coin chart.
-- Logic: same deviation as Step 1, counted per month; lag() compares each month with the one before,
-- to show whether a coin is getting better or worse.
-- Output: one row per coin per month: id, symbol, month, offpeg_days, prev_offpeg_days, change
with d as (
  select l.id, l.symbol, date_trunc('month', p.date) as month,
         abs(p.price_usd / case when l.currency = 'USD' then 1 else f.usd_per_unit end - 1) as dev
  from labels l join price_history p on p.id = l.id
  left join fx_rates f on f.currency = l.currency and f.date = p.date
  where l.treatment in ('usd', 'non_usd')
), m as (
  select id, symbol, month, count(case when dev > 0.005 then 1 end) as offpeg_days from d group by id, symbol, month
)
select id, symbol, month, offpeg_days,
       lag(offpeg_days) over (partition by id order by month) as prev_offpeg_days,
       offpeg_days - lag(offpeg_days) over (partition by id order by month) as change
from m
