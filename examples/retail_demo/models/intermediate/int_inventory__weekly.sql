select
    snapshot_date,
    product_id,
    sum(units_on_hand) as units_on_hand,
    sum(case when units_on_hand = 0 then 1 else 0 end) as stores_out_of_stock,
    count(*) as store_count
from {{ ref('stg_inventory_snapshots') }}
group by snapshot_date, product_id
