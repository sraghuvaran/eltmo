select
    cast(product_id as integer) as product_id,
    product_name,
    cast(category_id as integer) as category_id,
    cast(supplier_id as integer) as supplier_id,
    {{ money('list_price') }} as list_price,
    {{ money('unit_cost') }} as unit_cost,
    cast(launched_on as date) as launched_on,
    cast(is_active as boolean) as is_active
from {{ source('catalog', 'raw_products') }}
