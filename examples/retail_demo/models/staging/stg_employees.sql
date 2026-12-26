select
    cast(employee_id as integer) as employee_id,
    first_name || ' ' || last_name as full_name,
    cast(store_id as integer) as store_id,
    role,
    cast(hired_on as date) as hired_on,
    cast(left_on as date) as left_on,
    left_on is null as is_active
from {{ source('operations', 'raw_employees') }}
