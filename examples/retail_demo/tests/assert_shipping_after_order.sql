select *
from {{ ref('fct_shipments') }} as s
join {{ ref('fct_orders') }} as o on s.order_id = o.order_id
where s.shipped_at < o.ordered_at
