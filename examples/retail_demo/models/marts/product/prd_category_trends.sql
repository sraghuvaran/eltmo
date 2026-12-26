select
    cast(date_trunc('month', s.order_date) as date) as month_start,
    p.category_name,
    sum(s.units_sold) as units_sold,
    sum(s.net_revenue) as net_revenue
from {{ ref('int_products__sales_daily') }} as s
join {{ ref('dim_products') }} as p on s.product_id = p.product_id
group by 1, 2
