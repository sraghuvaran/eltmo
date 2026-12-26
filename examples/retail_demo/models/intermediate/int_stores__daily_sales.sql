select
    order_date,
    store_id,
    count(*) as order_count,
    sum(net_item_amount) as net_revenue,
    sum(margin_amount) as margin_amount
from {{ ref('int_orders__enriched') }}
where sales_channel = 'store' and is_revenue_order
group by order_date, store_id
