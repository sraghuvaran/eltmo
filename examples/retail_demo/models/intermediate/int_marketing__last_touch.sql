select
    order_id,
    customer_id,
    traffic_source as last_touch_source,
    started_at as last_touch_at,
    order_revenue
from {{ ref('int_sessions__converted') }}
where converted
