select
    a.product_id as product_a_id,
    b.product_id as product_b_id,
    count(distinct a.order_id) as orders_together
from {{ ref('stg_order_items') }} as a
join {{ ref('stg_order_items') }} as b
    on a.order_id = b.order_id and a.product_id < b.product_id
group by a.product_id, b.product_id
