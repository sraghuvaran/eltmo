select
    o.order_date,
    i.product_id,
    count(distinct i.order_id) as order_count,
    sum(i.quantity) as units_sold,
    sum(i.net_amount) as net_revenue,
    sum(i.margin_amount) as margin_amount
from {{ ref('int_order_items__priced') }} as i
join {{ ref('int_orders__enriched') }} as o on i.order_id = o.order_id
where o.is_revenue_order
group by o.order_date, i.product_id
