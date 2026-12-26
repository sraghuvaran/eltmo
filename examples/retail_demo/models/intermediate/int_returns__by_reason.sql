select
    cast(date_trunc('month', r.returned_on) as date) as return_month,
    r.return_reason,
    p.category_name,
    count(*) as return_count,
    sum(r.refund_amount) as refund_amount
from {{ ref('stg_returns') }} as r
left join {{ ref('int_products__with_category') }} as p on r.product_id = p.product_id
group by 1, 2, 3
