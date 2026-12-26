with ranked as (
    select
        *,
        row_number() over (partition by product_id, store_id order by snapshot_date desc) as recency_rank
    from {{ ref('stg_inventory_snapshots') }}
)

select snapshot_date, product_id, store_id, units_on_hand, reorder_point,
       units_on_hand <= reorder_point as below_reorder_point
from ranked
where recency_rank = 1
