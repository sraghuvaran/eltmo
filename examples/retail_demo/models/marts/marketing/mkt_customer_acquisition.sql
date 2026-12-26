with new_customers as (
    select cast(date_trunc('month', first_order_date) as date) as month_start, acquisition_channel, count(*) as new_customers
    from {{ ref('dim_customers') }}
    where first_order_date is not null
    group by 1, 2
),

spend as (
    select cast(date_trunc('month', spend_date) as date) as month_start, marketing_channel, sum(cost) as cost
    from {{ ref('int_marketing__spend_daily') }}
    group by 1, 2
)

select
    n.month_start,
    n.acquisition_channel,
    n.new_customers,
    coalesce(s.cost, 0) as cost,
    {{ money(safe_divide('s.cost', 'n.new_customers')) }} as cac
from new_customers as n
left join spend as s on n.month_start = s.month_start and n.acquisition_channel = s.marketing_channel
