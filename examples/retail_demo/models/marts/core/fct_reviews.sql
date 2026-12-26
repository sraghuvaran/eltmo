select
    r.review_id,
    r.order_id,
    r.product_id,
    r.customer_id,
    r.rating,
    r.reviewed_on,
    p.category_name
from {{ ref('stg_product_reviews') }} as r
left join {{ ref('int_products__with_category') }} as p on r.product_id = p.product_id
