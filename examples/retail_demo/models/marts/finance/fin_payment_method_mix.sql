select
    payment_month,
    payment_method,
    sum(case when payment_status = 'success' then amount else 0 end) as collected_amount,
    sum(case when payment_status = 'failed' then payment_count else 0 end) as failed_payments,
    {{ pct("sum(case when payment_status = 'failed' then payment_count else 0 end)", 'sum(payment_count)') }} as failure_rate_pct
from {{ ref('int_payments__by_method') }}
group by 1, 2
