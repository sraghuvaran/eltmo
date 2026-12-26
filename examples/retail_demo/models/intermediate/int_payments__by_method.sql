select
    cast(date_trunc('month', created_at) as date) as payment_month,
    payment_method,
    payment_status,
    count(*) as payment_count,
    sum(amount) as amount
from {{ ref('stg_payments') }}
group by 1, 2, 3
