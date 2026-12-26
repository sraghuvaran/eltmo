select
    c.campaign_id,
    c.campaign_name,
    c.marketing_channel,
    c.starts_on,
    c.ends_on,
    c.budget,
    c.total_cost,
    c.total_clicks,
    c.total_impressions,
    {{ pct('c.total_clicks', 'c.total_impressions') }} as ctr_pct,
    {{ money(safe_divide('c.total_cost', 'c.total_clicks')) }} as cost_per_click,
    {{ pct('c.total_cost', 'c.budget') }} as budget_used_pct
from {{ ref('dim_campaigns') }} as c
