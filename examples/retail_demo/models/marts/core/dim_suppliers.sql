select
    s.supplier_id,
    s.supplier_name,
    s.country_code,
    s.promised_lead_days,
    s.quality_score,
    count(p.product_id) as product_count
from {{ ref('stg_suppliers') }} as s
left join {{ ref('stg_products') }} as p on s.supplier_id = p.supplier_id
group by s.supplier_id, s.supplier_name, s.country_code, s.promised_lead_days, s.quality_score
