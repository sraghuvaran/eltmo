with spend as (
    select cast(date_trunc('month', spend_date) as date) as month_start, marketing_channel, sum(cost) as cost
    from {{ ref('int_marketing__spend_daily') }}
    group by 1, 2
),

revenue as (
    select cast(date_trunc('month', last_touch_at) as date) as month_start, last_touch_source as marketing_channel,
           sum(order_revenue) as attributed_revenue
    from {{ ref('int_marketing__last_touch') }}
    group by 1, 2
)

select
    coalesce(s.month_start, r.month_start) as month_start,
    coalesce(s.marketing_channel, r.marketing_channel) as marketing_channel,
    coalesce(s.cost, 0) as cost,
    coalesce(r.attributed_revenue, 0) as attributed_revenue,
    round({{ safe_divide('r.attributed_revenue', 's.cost') }}, 2) as roas
from spend as s
full outer join revenue as r on s.month_start = r.month_start and s.marketing_channel = r.marketing_channel
