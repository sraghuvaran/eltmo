select
    p.product_id,
    p.product_name,
    p.category_name,
    coalesce(sum(s.units_sold), 0) as units_sold,
    coalesce(max(r.units_returned), 0) as units_returned,
    {{ pct('coalesce(max(r.units_returned), 0)', 'sum(s.units_sold)') }} as return_rate_pct
from {{ ref('dim_products') }} as p
left join {{ ref('int_products__sales_daily') }} as s on p.product_id = s.product_id
left join {{ ref('int_products__returns') }} as r on p.product_id = r.product_id
group by p.product_id, p.product_name, p.category_name
