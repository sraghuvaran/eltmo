select
    cast(store_id as integer) as store_id,
    store_name,
    city,
    region,
    country as country_code,
    cast(opened_on as date) as opened_on,
    cast(square_feet as integer) as square_feet
from {{ source('operations', 'raw_stores') }}
