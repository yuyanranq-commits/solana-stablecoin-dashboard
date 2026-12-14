-- Step 4. Who holds the coin, and what did Jupiter quote?
-- Logic:
--   1. Use the latest batch of the top 40 holders and of the Jupiter quotes.
--   2. Split the holders into three groups:
--        labeled            CoinGecko knows who it is (exchange, protocol, issuer)
--        program-controlled no private key controls it (a pool, vault, escrow): the market, not a seller
--        unidentified       everyone else: the holders whose sale could hurt other holders
--   3. Per coin: the share held by each group, the largest unidentified holder (share and dollars),
--      and the top 10 unidentified holders together (row_number ranks them within each coin).
--   4. Add the quotes: what a $100 sale returns (used in the liquidity grade) and how much of the
--      largest unidentified wallet could leave within 2% (the stress test).
-- Output: one row per graded coin.
with t as (select * from top_holders where fetched_at = (select max(fetched_at) from top_holders)),
q as (select * from whale_quotes where fetched_at = (select max(fetched_at) from whale_quotes)),
u as (
  select id, pct, row_number() over (partition by id order by pct desc) as rn
  from t where (label is null or label = '') and coalesce(program_controlled, false) = false
),
w as (
  select id, count(*) as n_holders_returned,
         count(case when label is not null and label <> '' then 1 end) as n_labeled,
         sum(case when label is not null and label <> '' then pct end) as labeled_pct,
         sum(case when (label is null or label = '') and program_controlled then pct end) as program_pct,
         max(case when (label is null or label = '') and coalesce(program_controlled, false) = false then pct end) as largest_unknown_pct,
         max(case when (label is null or label = '') and coalesce(program_controlled, false) = false then value_usd end) as largest_unknown_usd
  from t group by id
),
u10 as (select id, sum(pct) as unknown_top10_pct from u where rn <= 10 group by id)
select l.id, w.n_holders_returned, w.n_labeled, w.labeled_pct, w.program_pct, w.largest_unknown_pct, w.largest_unknown_usd,
       u10.unknown_top10_pct, q.retail_usdc_out, q.retail_status, q.exit_fraction_2pct, q.full_impact, q.status as exit_status
from labels l
left join w on w.id = l.id
left join u10 on u10.id = l.id
left join q on q.id = l.id
where l.treatment in ('usd', 'non_usd', 'yield')
