select
    customer_id,
    count(*) as order_count,
    sum(case when is_revenue_order then 1 else 0 end) as revenue_order_count,
    min(order_date) as first_order_date,
    max(order_date) as last_order_date,
    sum(case when is_revenue_order then net_item_amount else 0 end) as lifetime_revenue,
    sum(case when is_revenue_order then margin_amount else 0 end) as lifetime_margin,
    sum(refund_amount) as lifetime_refunds,
    avg(case when is_revenue_order then net_item_amount end) as avg_order_value
from {{ ref('int_orders__enriched') }}
group by customer_id
