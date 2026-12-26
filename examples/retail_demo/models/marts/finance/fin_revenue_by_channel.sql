select
    cast(date_trunc('month', order_date) as date) as month_start,
    sales_channel,
    count(*) as order_count,
    sum(net_revenue) as net_revenue,
    sum(margin_amount) as gross_margin
from {{ ref('fct_orders') }}
where is_revenue_order
group by 1, 2
