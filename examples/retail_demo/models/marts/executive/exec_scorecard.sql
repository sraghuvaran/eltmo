with this_year as (
    select sum(net_revenue) as revenue, sum(orders) as orders from {{ ref('exec_kpi_monthly') }}
    where month_start >= date '2026-01-01'
),

last_year as (
    select sum(net_revenue) as revenue, sum(orders) as orders from {{ ref('exec_kpi_monthly') }}
    where month_start between date '2025-01-01' and date '2025-11-30'
)

select
    'net_revenue' as kpi, t.revenue as current_value, l.revenue as prior_value,
    {{ pct('t.revenue - l.revenue', 'l.revenue') }} as change_pct
from this_year as t cross join last_year as l
union all
select
    'orders', t.orders, l.orders, {{ pct('t.orders - l.orders', 'l.orders') }}
from this_year as t cross join last_year as l
union all
select
    'active_customers',
    (select count(*) from {{ ref('dim_customers') }} where last_order_date >= date '2026-01-01'),
    (select count(*) from {{ ref('dim_customers') }} where last_order_date between date '2025-01-01' and date '2025-11-30'),
    null
