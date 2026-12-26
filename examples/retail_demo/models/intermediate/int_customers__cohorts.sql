select
    c.customer_id,
    cast(date_trunc('month', h.first_order_date) as date) as cohort_month,
    cast(date_trunc('month', o.order_date) as date) as activity_month,
    {{ days_between('h.first_order_date', 'o.order_date') }} / 30 as months_since_first_order
from {{ ref('stg_customers') }} as c
join {{ ref('int_customers__order_history') }} as h on c.customer_id = h.customer_id
join {{ ref('int_orders__enriched') }} as o on c.customer_id = o.customer_id and o.is_revenue_order
