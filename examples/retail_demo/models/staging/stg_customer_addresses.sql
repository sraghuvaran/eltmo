select
    cast(address_id as integer) as address_id,
    cast(customer_id as integer) as customer_id,
    street,
    city,
    region,
    country as country_code,
    cast(postal_code as varchar) as postal_code,
    cast(valid_from as timestamp) as valid_from
from {{ source('shop', 'raw_customer_addresses') }}
