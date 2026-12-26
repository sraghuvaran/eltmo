select
    c.customer_id,
    c.full_name,
    c.customer_tier,
    c.lifetime_revenue,
    r.recency_days,
    s.segment,
    case
        when r.recency_days > 240 then 'churned'
        when r.recency_days > 120 and s.segment in ('at_risk', 'hibernating') then 'high'
        when r.recency_days > 90 then 'medium'
        else 'low'
    end as churn_risk
from {{ ref('cx_customer_360') }} as c
join {{ ref('int_customers__rfm') }} as r on c.customer_id = r.customer_id
join {{ ref('cx_rfm_segments') }} as s on c.customer_id = s.customer_id
