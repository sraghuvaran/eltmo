select
    l.product_id,
    p.product_name,
    p.category_name,
    sum(l.units_on_hand) as units_on_hand,
    sum(case when l.below_reorder_point then 1 else 0 end) as stores_below_reorder_point,
    max(l.snapshot_date) as as_of
from {{ ref('int_inventory__latest') }} as l
join {{ ref('dim_products') }} as p on l.product_id = p.product_id
group by l.product_id, p.product_name, p.category_name
