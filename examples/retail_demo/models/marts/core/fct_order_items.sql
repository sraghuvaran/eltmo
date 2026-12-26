select
    i.order_item_id,
    i.order_id,
    o.customer_id,
    o.order_date,
    i.product_id,
    i.quantity,
    i.unit_price,
    i.discount_amount,
    i.net_amount,
    i.margin_amount
from {{ ref('int_order_items__priced') }} as i
join {{ ref('int_orders__enriched') }} as o on i.order_id = o.order_id
where o.is_revenue_order
