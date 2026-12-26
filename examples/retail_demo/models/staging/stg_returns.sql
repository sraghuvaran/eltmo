select
    cast(return_id as integer) as return_id,
    cast(order_id as integer) as order_id,
    cast(product_id as integer) as product_id,
    cast(quantity as integer) as quantity,
    cast(returned_on as date) as returned_on,
    reason as return_reason,
    {{ money('refund_amount') }} as refund_amount
from {{ source('shop', 'raw_returns') }}
