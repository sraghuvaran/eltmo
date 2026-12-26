select
    o.order_id,
    o.order_date,
    o.order_total,
    {{ money('e.amount_paid') }} as amount_paid,
    {{ money('e.amount_paid - o.order_total') }} as difference
from {{ ref('fct_orders') }} as o
join {{ ref('int_orders__enriched') }} as e on o.order_id = e.order_id
where o.order_status <> 'cancelled'
  and abs(e.amount_paid - o.order_total) > 0.05
