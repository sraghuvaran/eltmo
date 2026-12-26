select
    contact_channel,
    count(csat_score) as responses,
    round(avg(csat_score), 2) as avg_csat,
    {{ pct('sum(case when csat_score >= 4 then 1 else 0 end)', 'count(csat_score)') }} as satisfied_pct
from {{ ref('fct_support_tickets') }}
group by 1
