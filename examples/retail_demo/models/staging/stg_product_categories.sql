select
    cast(category_id as integer) as category_id,
    category_name,
    department
from {{ source('catalog', 'raw_product_categories') }}
