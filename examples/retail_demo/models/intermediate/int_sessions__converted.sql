select
    s.session_id,
    s.customer_id,
    s.started_at,
    s.session_date,
    s.traffic_source,
    s.device,
    s.page_views,
    s.added_to_cart,
    s.reached_checkout,
    s.order_id,
    s.order_id is not null as converted,
    o.net_item_amount as order_revenue
from {{ ref('stg_web_sessions') }} as s
left join {{ ref('int_orders__enriched') }} as o on s.order_id = o.order_id
