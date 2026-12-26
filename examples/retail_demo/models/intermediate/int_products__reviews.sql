select
    product_id,
    count(*) as review_count,
    avg(rating) as avg_rating,
    sum(case when rating <= 2 then 1 else 0 end) as negative_review_count,
    sum(case when rating >= 4 then 1 else 0 end) as positive_review_count
from {{ ref('stg_product_reviews') }}
group by product_id
