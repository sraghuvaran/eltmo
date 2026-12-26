select
    i.order_item_id,
    i.order_id,
    i.product_id,
    i.quantity,
    i.unit_price,
    i.discount_amount,
    {{ money('i.unit_price * i.quantity') }} as gross_amount,
    {{ money('i.unit_price * i.quantity - i.discount_amount') }} as net_amount,
    {{ money('p.unit_cost * i.quantity') }} as cost_amount,
    {{ money('i.unit_price * i.quantity - i.discount_amount - p.unit_cost * i.quantity') }} as margin_amount
from {{ ref('stg_order_items') }} as i
left join {{ ref('stg_products') }} as p on i.product_id = p.product_id
