select
    cast(review_id as integer) as review_id,
    cast(order_id as integer) as order_id,
    cast(product_id as integer) as product_id,
    cast(customer_id as integer) as customer_id,
    cast(rating as integer) as rating,
    cast(reviewed_on as date) as reviewed_on
from {{ source('web', 'raw_product_reviews') }}
