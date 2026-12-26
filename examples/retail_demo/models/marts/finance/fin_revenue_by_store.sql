select
    cast(date_trunc('month', d.order_date) as date) as month_start,
    s.store_id,
    s.store_name,
    s.region,
    sum(d.order_count) as order_count,
    sum(d.net_revenue) as net_revenue,
    {{ safe_divide('sum(d.net_revenue)', 'max(s.square_feet)') }} as revenue_per_sq_ft
from {{ ref('int_stores__daily_sales') }} as d
join {{ ref('dim_stores') }} as s on d.store_id = s.store_id
group by 1, 2, 3, 4
