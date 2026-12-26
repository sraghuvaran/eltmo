select
    cast(purchase_order_id as integer) as purchase_order_id,
    cast(supplier_id as integer) as supplier_id,
    cast(product_id as integer) as product_id,
    cast(quantity as integer) as quantity,
    {{ money('unit_cost') }} as unit_cost,
    cast(ordered_on as date) as ordered_on,
    cast(received_on as date) as received_on
from {{ source('catalog', 'raw_purchase_orders') }}
