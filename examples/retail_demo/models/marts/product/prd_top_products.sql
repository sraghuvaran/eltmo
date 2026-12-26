select
    p.product_id,
    p.product_name,
    p.category_name,
    sum(s.units_sold) as units_sold,
    sum(s.net_revenue) as net_revenue,
    sum(s.margin_amount) as gross_margin,
    rank() over (order by sum(s.net_revenue) desc) as revenue_rank
from {{ ref('int_products__sales_daily') }} as s
join {{ ref('dim_products') }} as p on s.product_id = p.product_id
group by p.product_id, p.product_name, p.category_name
