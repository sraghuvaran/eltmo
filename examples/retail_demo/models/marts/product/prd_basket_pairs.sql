select
    pr.product_a_id,
    a.product_name as product_a_name,
    pr.product_b_id,
    b.product_name as product_b_name,
    pr.orders_together
from {{ ref('int_order_items__pairs') }} as pr
join {{ ref('dim_products') }} as a on pr.product_a_id = a.product_id
join {{ ref('dim_products') }} as b on pr.product_b_id = b.product_id
where pr.orders_together >= 2
