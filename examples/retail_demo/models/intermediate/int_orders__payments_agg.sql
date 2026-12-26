select
    order_id,
    count(*) as payment_count,
    sum(case when payment_status = 'success' then amount else 0 end) as amount_paid,
    sum(case when payment_status = 'failed' then 1 else 0 end) as failed_payment_count,
    max(case when payment_method = 'gift_card' then 1 else 0 end) = 1 as used_gift_card,
    min(created_at) as first_payment_at
from {{ ref('stg_payments') }}
group by order_id
