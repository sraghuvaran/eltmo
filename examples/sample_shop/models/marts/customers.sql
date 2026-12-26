with order_stats as (
    select
        customer_id,
        min(order_date) as first_order_date,
        max(order_date) as most_recent_order_date,
        count(*) as number_of_orders,
        sum(amount) as lifetime_value
    from {{ ref('orders') }}
    group by customer_id
)

select
    c.customer_id,
    c.full_name,
    c.email,
    s.first_order_date,
    s.most_recent_order_date,
    coalesce(s.number_of_orders, 0) as number_of_orders,
    cast(coalesce(s.lifetime_value, 0) as numeric(18, 2)) as lifetime_value
from {{ ref('stg_customers') }} as c
left join order_stats as s on c.customer_id = s.customer_id
