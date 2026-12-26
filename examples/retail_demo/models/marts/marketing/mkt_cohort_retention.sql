with cohort_size as (
    select cohort_month, count(distinct customer_id) as customers
    from {{ ref('int_customers__cohorts') }}
    group by 1
)

select
    c.cohort_month,
    c.months_since_first_order,
    count(distinct c.customer_id) as active_customers,
    s.customers as cohort_customers,
    {{ pct('count(distinct c.customer_id)', 's.customers') }} as retention_pct
from {{ ref('int_customers__cohorts') }} as c
join cohort_size as s on c.cohort_month = s.cohort_month
group by c.cohort_month, c.months_since_first_order, s.customers
