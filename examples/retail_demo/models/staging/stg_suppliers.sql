select
    cast(supplier_id as integer) as supplier_id,
    supplier_name,
    country as country_code,
    cast(promised_lead_days as integer) as promised_lead_days,
    cast(quality_score as numeric(4, 2)) as quality_score
from {{ source('catalog', 'raw_suppliers') }}
