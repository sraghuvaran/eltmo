with sales as (
    select store_id, sum(order_count) as orders_last_90d
    from {{ ref('int_stores__daily_sales') }}
    where order_date > date '2026-09-01'
    group by store_id
)

select
    s.store_id,
    s.store_name,
    s.active_employee_count,
    coalesce(sa.orders_last_90d, 0) as orders_last_90d,
    round({{ safe_divide('sa.orders_last_90d', 's.active_employee_count') }}, 1) as orders_per_employee
from {{ ref('dim_stores') }} as s
left join sales as sa on s.store_id = sa.store_id
