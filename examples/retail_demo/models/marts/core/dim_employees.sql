select e.*, s.store_name
from {{ ref('stg_employees') }} as e
left join {{ ref('stg_stores') }} as s on e.store_id = s.store_id
