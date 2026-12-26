select
    cast(date_trunc('week', shipped_at) as date) as week_start,
    carrier,
    service_level,
    count(*) as shipments,
    round(avg(hours_to_ship), 1) as avg_hours_to_ship,
    round(avg(days_in_transit), 1) as avg_days_in_transit,
    {{ pct('sum(case when delivered_on_time then 1 else 0 end)', 'sum(case when delivered_at is not null then 1 else 0 end)') }} as on_time_pct
from {{ ref('fct_shipments') }}
group by 1, 2, 3
