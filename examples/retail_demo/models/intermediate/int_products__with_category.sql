select
    p.product_id,
    p.product_name,
    p.category_id,
    c.category_name,
    c.department,
    p.supplier_id,
    s.supplier_name,
    p.list_price,
    p.unit_cost,
    {{ money('p.list_price - p.unit_cost') }} as unit_margin,
    {{ pct('p.list_price - p.unit_cost', 'p.list_price') }} as margin_pct,
    p.launched_on,
    p.is_active
from {{ ref('stg_products') }} as p
left join {{ ref('stg_product_categories') }} as c on p.category_id = c.category_id
left join {{ ref('stg_suppliers') }} as s on p.supplier_id = s.supplier_id
