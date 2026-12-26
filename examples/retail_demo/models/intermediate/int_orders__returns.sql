select
    order_id,
    count(*) as returned_line_count,
    sum(quantity) as returned_units,
    sum(refund_amount) as refund_amount,
    min(returned_on) as first_returned_on
from {{ ref('stg_returns') }}
group by order_id
