select
    w.snapshot_date,
    w.product_id,
    p.category_name,
    w.units_on_hand,
    w.stores_out_of_stock,
    w.store_count
from {{ ref('int_inventory__weekly') }} as w
left join {{ ref('int_products__with_category') }} as p on w.product_id = p.product_id
