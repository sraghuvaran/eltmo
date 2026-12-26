-- Every revenue order should have collected at least its item revenue.
-- Fails when payments go missing or are duplicated upstream.
{{ config(severity='warn', warn_if='>10', error_if='>100') }}

select order_id, order_total, amount_paid
from {{ ref('fin_payment_reconciliation') }}
