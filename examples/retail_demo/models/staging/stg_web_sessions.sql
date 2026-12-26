select
    cast(session_id as integer) as session_id,
    cast(customer_id as integer) as customer_id,
    cast(started_at as timestamp) as started_at,
    cast(started_at as date) as session_date,
    cast(page_views as integer) as page_views,
    utm_source as traffic_source,
    device,
    cast(added_to_cart as boolean) as added_to_cart,
    cast(reached_checkout as boolean) as reached_checkout,
    cast(order_id as integer) as order_id
from {{ source('web', 'raw_web_sessions') }}
