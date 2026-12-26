select
    cast(snapshot_date as date) as snapshot_date,
    cast(product_id as integer) as product_id,
    cast(store_id as integer) as store_id,
    cast(units_on_hand as integer) as units_on_hand,
    cast(reorder_point as integer) as reorder_point
from {{ source('operations', 'raw_inventory_snapshots') }}
