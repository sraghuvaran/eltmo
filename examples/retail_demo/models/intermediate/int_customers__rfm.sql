with base as (
    select
        customer_id,
        {{ days_between('last_order_date', "date '2026-12-01'") }} as recency_days,
        revenue_order_count as frequency,
        lifetime_revenue as monetary
    from {{ ref('int_customers__order_history') }}
    where revenue_order_count > 0
)

select
    customer_id,
    recency_days,
    frequency,
    monetary,
    6 - ntile(5) over (order by recency_days) as recency_score,
    ntile(5) over (order by frequency) as frequency_score,
    ntile(5) over (order by monetary) as monetary_score
from base
