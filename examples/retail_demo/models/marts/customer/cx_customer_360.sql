select
    c.customer_id,
    c.full_name,
    c.email,
    c.customer_tier,
    c.city,
    c.country_code,
    c.order_count,
    c.lifetime_revenue,
    c.first_order_date,
    c.last_order_date,
    r.recency_score,
    r.frequency_score,
    r.monetary_score,
    coalesce(t.ticket_count, 0) as ticket_count,
    t.avg_csat_score,
    f.first_touch_source
from {{ ref('dim_customers') }} as c
left join {{ ref('int_customers__rfm') }} as r on c.customer_id = r.customer_id
left join {{ ref('int_customers__support_summary') }} as t on c.customer_id = t.customer_id
left join {{ ref('int_marketing__first_touch') }} as f on c.customer_id = f.customer_id
