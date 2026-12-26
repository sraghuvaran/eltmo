select
    cast(date_trunc('month', i.order_date) as date) as month_start,
    p.category_name,
    p.department,
    sum(i.net_amount) as net_revenue,
    sum(i.margin_amount) as gross_margin,
    {{ pct('sum(i.margin_amount)', 'sum(i.net_amount)') }} as gross_margin_pct
from {{ ref('fct_order_items') }} as i
join {{ ref('dim_products') }} as p on i.product_id = p.product_id
group by 1, 2, 3
