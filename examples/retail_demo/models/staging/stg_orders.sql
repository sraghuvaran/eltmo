select
    cast(id as integer) as order_id,
    cast(customer_id as integer) as customer_id,
    cast(ordered_at as timestamp) as ordered_at,
    cast(ordered_at as date) as order_date,
    status as order_status,
    channel as sales_channel,
    cast(store_id as integer) as store_id,
    cast(promotion_id as integer) as promotion_id,
    {{ money('shipping_fee') }} as shipping_fee,
    {{ money('tax_amount') }} as tax_amount
from {{ source('shop', 'raw_orders') }}
