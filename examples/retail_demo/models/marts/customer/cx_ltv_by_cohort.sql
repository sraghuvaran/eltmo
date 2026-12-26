select
    cast(date_trunc('month', first_order_date) as date) as cohort_month,
    acquisition_channel,
    count(*) as customers,
    round(avg(lifetime_revenue), 2) as avg_lifetime_revenue,
    round(avg(order_count), 2) as avg_orders
from {{ ref('dim_customers') }}
where first_order_date is not null
group by 1, 2
