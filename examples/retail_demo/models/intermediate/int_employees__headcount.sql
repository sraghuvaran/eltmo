select
    store_id,
    count(*) as employee_count,
    sum(case when is_active then 1 else 0 end) as active_employee_count,
    sum(case when role = 'manager' and is_active then 1 else 0 end) as active_managers
from {{ ref('stg_employees') }}
group by store_id
