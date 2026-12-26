select
    category_name,
    count(*) as review_count,
    round(avg(rating), 2) as avg_rating,
    {{ pct('sum(case when rating >= 4 then 1 else 0 end)', 'count(*)') }} as positive_pct
from {{ ref('fct_reviews') }}
group by 1
