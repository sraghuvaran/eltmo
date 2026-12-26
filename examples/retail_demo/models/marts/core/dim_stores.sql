select
    s.store_id,
    s.store_name,
    s.city,
    s.region,
    s.country_code,
    s.opened_on,
    s.square_feet,
    coalesce(h.active_employee_count, 0) as active_employee_count
from {{ ref('stg_stores') }} as s
left join {{ ref('int_employees__headcount') }} as h on s.store_id = h.store_id
