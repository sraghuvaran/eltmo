select
    customer_id,
    count(*) as ticket_count,
    sum(case when resolved_at is null then 1 else 0 end) as open_ticket_count,
    avg(csat_score) as avg_csat_score,
    max(opened_at) as last_ticket_at
from {{ ref('stg_support_tickets') }}
group by customer_id
