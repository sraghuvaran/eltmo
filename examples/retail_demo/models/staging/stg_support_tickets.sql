select
    cast(ticket_id as integer) as ticket_id,
    cast(customer_id as integer) as customer_id,
    cast(order_id as integer) as order_id,
    cast(opened_at as timestamp) as opened_at,
    cast(resolved_at as timestamp) as resolved_at,
    topic,
    contact_channel,
    priority,
    cast(csat_score as integer) as csat_score
from {{ source('support', 'raw_support_tickets') }}
