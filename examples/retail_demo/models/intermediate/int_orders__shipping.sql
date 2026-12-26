select
    s.order_id,
    s.carrier,
    s.service_level,
    s.shipped_at,
    s.delivered_at,
    {{ hours_between('o.ordered_at', 's.shipped_at') }} as hours_to_ship,
    {{ days_between('s.shipped_at', 's.delivered_at') }} as days_in_transit,
    case
        when s.delivered_at is null then null
        when s.service_level = 'express' then {{ days_between('s.shipped_at', 's.delivered_at') }} <= 2
        else {{ days_between('s.shipped_at', 's.delivered_at') }} <= 5
    end as delivered_on_time
from {{ ref('stg_shipments') }} as s
join {{ ref('stg_orders') }} as o on s.order_id = o.order_id
