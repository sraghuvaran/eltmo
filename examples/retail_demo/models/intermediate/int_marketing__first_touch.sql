with touches as (
    select
        customer_id,
        traffic_source,
        started_at,
        row_number() over (partition by customer_id order by started_at) as touch_rank
    from {{ ref('stg_web_sessions') }}
    where customer_id is not null
)

select customer_id, traffic_source as first_touch_source, started_at as first_touch_at
from touches
where touch_rank = 1
