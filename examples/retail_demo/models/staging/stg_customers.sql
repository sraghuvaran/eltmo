select
    cast(id as integer) as customer_id,
    first_name,
    last_name,
    first_name || ' ' || last_name as full_name,
    lower(email) as email,
    cast(signup_date as date) as signup_date,
    acquisition_channel,
    cast(marketing_opt_in as boolean) as is_marketing_opt_in,
    cast(birth_date as date) as birth_date
from {{ source('shop', 'raw_customers') }}
