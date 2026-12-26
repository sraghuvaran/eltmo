select
    p.payment_id,
    p.order_id,
    o.customer_id,
    p.payment_method,
    p.payment_status,
    p.amount,
    p.created_at
from {{ ref('stg_payments') }} as p
left join {{ ref('stg_orders') }} as o on p.order_id = o.order_id
