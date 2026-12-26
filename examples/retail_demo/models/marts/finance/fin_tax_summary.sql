select
    cast(date_trunc('quarter', o.order_date) as date) as quarter_start,
    coalesce(s.region, 'online') as tax_region,
    sum(e.tax_amount) as tax_collected,
    sum(e.net_item_amount) as taxable_sales
from {{ ref('fct_orders') }} as o
join {{ ref('int_orders__enriched') }} as e on o.order_id = e.order_id
left join {{ ref('dim_stores') }} as s on o.store_id = s.store_id
where o.is_revenue_order
group by 1, 2
