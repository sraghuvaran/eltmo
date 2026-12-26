select
    cast(date_trunc('week', opened_at) as date) as week_start,
    topic,
    priority,
    count(*) as tickets,
    round(avg(hours_to_resolve), 1) as avg_hours_to_resolve,
    {{ pct('sum(case when met_sla then 1 else 0 end)', 'count(resolved_at)') }} as sla_met_pct,
    round(avg(csat_score), 2) as avg_csat
from {{ ref('fct_support_tickets') }}
group by 1, 2, 3
