select
    cast(shipment_id as integer) as shipment_id,
    cast(order_id as integer) as order_id,
    carrier,
    service_level,
    cast(shipped_at as timestamp) as shipped_at,
    cast(delivered_at as timestamp) as delivered_at
from {{ source('shop', 'raw_shipments') }}
