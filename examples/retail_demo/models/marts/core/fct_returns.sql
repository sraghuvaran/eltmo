select
    r.return_id,
    r.order_id,
    o.customer_id,
    r.product_id,
    r.quantity,
    r.returned_on,
    r.return_reason,
    r.refund_amount
from {{ ref('stg_returns') }} as r
join {{ ref('stg_orders') }} as o on r.order_id = o.order_id
