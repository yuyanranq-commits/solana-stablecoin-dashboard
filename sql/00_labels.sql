-- Treatment of each coin, from review.csv (official CoinGecko labels + manual review).
-- Manual decision wins; otherwise the official currency label decides.
-- Output: id, symbol, treatment, note
select s.id,
       r.symbol,
       case
         when r.your_decision is not null and r.your_decision <> '' then r.your_decision
         when r.official_currency = 'USD' and r.official_type like '%Yield-Bearing%' then 'yield'
         when r.official_currency = 'USD' then 'usd'
         else 'non_usd'
       end as treatment,
       r.note
from read_csv_auto('review.csv', all_varchar = true) r
join (select distinct id, symbol from stablecoins) s on s.symbol = r.symbol
