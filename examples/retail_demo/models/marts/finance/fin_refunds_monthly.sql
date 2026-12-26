select
    cast(date_trunc('month', returned_on) as date) as month_start,
    count(*) as return_count,
    sum(refund_amount) as refund_amount
from {{ ref('fct_returns') }}
group by 1
