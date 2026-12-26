select
    o.order_date,
    count(*) as orders,
    sum(case when o.order_status = 'cancelled' then 1 else 0 end) as cancelled,
    sum(case when sh.shipped_at is not null then 1 else 0 end) as shipped,
    round(avg(sh.hours_to_ship), 1) as avg_hours_to_ship
from {{ ref('fct_orders') }} as o
left join {{ ref('fct_shipments') }} as sh on o.order_id = sh.order_id
where o.sales_channel <> 'store'
group by 1
