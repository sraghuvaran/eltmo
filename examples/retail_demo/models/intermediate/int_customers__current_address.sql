with ranked as (
    select
        *,
        row_number() over (partition by customer_id order by valid_from desc) as recency_rank
    from {{ ref('stg_customer_addresses') }}
)

select customer_id, address_id, city, region, country_code, postal_code
from ranked
where recency_rank = 1
