with first_touch as (
    select f.first_touch_source as channel, sum(o.net_revenue) as revenue
    from {{ ref('int_marketing__first_touch') }} as f
    join {{ ref('fct_orders') }} as o on f.customer_id = o.customer_id and o.is_revenue_order
    group by 1
),

last_touch as (
    select last_touch_source as channel, sum(order_revenue) as revenue
    from {{ ref('int_marketing__last_touch') }}
    group by 1
)

select
    coalesce(f.channel, l.channel) as channel,
    coalesce(f.revenue, 0) as first_touch_revenue,
    coalesce(l.revenue, 0) as last_touch_revenue
from first_touch as f
full outer join last_touch as l on f.channel = l.channel
