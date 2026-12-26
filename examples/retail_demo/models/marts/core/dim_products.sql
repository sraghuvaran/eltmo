select
    p.product_id,
    p.product_name,
    p.category_name,
    p.department,
    p.supplier_name,
    p.list_price,
    p.unit_cost,
    cast(p.margin_pct as numeric(6, 2)) as margin_pct,
    p.launched_on,
    p.is_active,
    cast(coalesce(r.review_count, 0) as integer) as review_count,
    cast(round(cast(r.avg_rating as numeric), 2) as numeric(4, 2)) as avg_rating
from {{ ref('int_products__with_category') }} as p
left join {{ ref('int_products__reviews') }} as r on p.product_id = r.product_id
