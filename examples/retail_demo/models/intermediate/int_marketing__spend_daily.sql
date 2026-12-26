select
    s.spend_date,
    c.marketing_channel,
    s.campaign_id,
    sum(s.impressions) as impressions,
    sum(s.clicks) as clicks,
    sum(s.cost) as cost
from {{ ref('stg_ad_spend') }} as s
join {{ ref('stg_marketing_campaigns') }} as c on s.campaign_id = c.campaign_id
group by s.spend_date, c.marketing_channel, s.campaign_id
