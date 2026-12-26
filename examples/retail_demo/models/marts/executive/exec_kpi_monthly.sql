select
    cast(date_trunc('month', date_day) as date) as month_start,
    sum(order_count) as orders,
    sum(net_revenue) as net_revenue,
    sum(gross_margin) as gross_margin,
    sum(sessions) as sessions,
    sum(ad_spend) as ad_spend,
    round({{ safe_divide('sum(net_revenue)', 'sum(ad_spend)') }}, 2) as revenue_per_ad_dollar
from {{ ref('exec_kpi_daily') }}
group by 1
