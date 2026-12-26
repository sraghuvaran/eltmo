select
    ticket_id,
    customer_id,
    order_id,
    opened_at,
    resolved_at,
    topic,
    contact_channel,
    priority,
    csat_score,
    {{ hours_between('opened_at', 'resolved_at') }} as hours_to_resolve,
    case priority when 'high' then 8 when 'normal' then 24 else 72 end as sla_hours,
    case when resolved_at is null then null
         else {{ hours_between('opened_at', 'resolved_at') }} <= case priority when 'high' then 8 when 'normal' then 24 else 72 end
    end as met_sla
from {{ ref('stg_support_tickets') }}
