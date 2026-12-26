select
    cast(date_trunc('month', date_day) as date) as month_start,
    sum(order_count) as order_count,
    sum(net_revenue) as net_revenue,
    sum(gross_margin) as gross_margin,
    sum(refunds) as refunds,
    {{ pct('sum(gross_margin)', 'sum(net_revenue)') }} as gross_margin_pct
from {{ ref('fin_daily_revenue') }}
group by 1
