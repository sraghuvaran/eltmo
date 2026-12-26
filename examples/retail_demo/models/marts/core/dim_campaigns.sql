select
    c.campaign_id,
    c.campaign_name,
    c.marketing_channel,
    c.starts_on,
    c.ends_on,
    c.budget,
    coalesce(sum(s.cost), 0) as total_cost,
    coalesce(sum(s.clicks), 0) as total_clicks,
    coalesce(sum(s.impressions), 0) as total_impressions
from {{ ref('stg_marketing_campaigns') }} as c
left join {{ ref('int_marketing__spend_daily') }} as s on c.campaign_id = s.campaign_id
group by c.campaign_id, c.campaign_name, c.marketing_channel, c.starts_on, c.ends_on, c.budget
