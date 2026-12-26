with source as (
    select * from {{ source('shop', 'raw_payments') }}
    {% if var('demo_inject_issues') %}
    -- simulated upstream bug: a replayed batch of payments and a sign flip
    union all
    select * from {{ source('shop', 'raw_payments') }} where id % 50 = 0
    union all
    select id + 1000000, order_id, payment_method, -amount_cents, created_at, status
    from {{ source('shop', 'raw_payments') }} where id % 97 = 0
    {% endif %}
)

select
    cast(id as integer) as payment_id,
    cast(order_id as integer) as order_id,
    payment_method,
    {{ cents_to_dollars('amount_cents') }} as amount,
    cast(created_at as timestamp) as created_at,
    status as payment_status
from source
