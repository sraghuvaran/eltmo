select
    session_date,
    traffic_source,
    count(*) as sessions,
    sum(case when added_to_cart then 1 else 0 end) as added_to_cart,
    sum(case when reached_checkout then 1 else 0 end) as reached_checkout,
    sum(case when converted then 1 else 0 end) as orders,
    {{ pct('sum(case when converted then 1 else 0 end)', 'count(*)') }} as conversion_rate_pct
from {{ ref('fct_sessions') }}
group by 1, 2
