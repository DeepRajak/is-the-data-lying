-- People edit the contract by hand. Swapping "warn" and "fail" would turn every warning into a fail.
-- Where only one of the two is set, the comparison is null and there is nothing to compare.

select feed_id
from {{ ref('stg_limits') }}
where freshness_fail_above < freshness_warn_above
    or quiet_fail_above < quiet_warn_above
    or volume_fail_below > volume_warn_below
    or volume_fail_above < volume_warn_above
    or volume_warn_above < volume_warn_below
    or missing_field_fail_above < missing_field_warn_above
    or duplicate_fail_above < duplicate_warn_above
