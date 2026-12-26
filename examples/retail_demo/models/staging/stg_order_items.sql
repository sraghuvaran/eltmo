select
    cast(id as integer) as order_item_id,
    cast(order_id as integer) as order_id,
    cast(product_id as integer) as product_id,
    cast(quantity as integer) as quantity,
    {{ money('unit_price') }} as unit_price,
    {{ money('discount_amount') }} as discount_amount
from {{ source('shop', 'raw_order_items') }}
