select
    product_id,
    count(*) as return_count,
    sum(quantity) as units_returned,
    sum(refund_amount) as refund_amount
from {{ ref('stg_returns') }}
group by product_id
