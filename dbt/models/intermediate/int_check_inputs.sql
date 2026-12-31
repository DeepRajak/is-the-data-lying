-- Everything the checks compare, side by side: what we measured, the usual amount and the limits.
-- Only hours we managed to read are here, because a failed read leaves nothing else to judge.

select
    observations.observation_id,
    observations.feed_id,
    observations.delay_seconds,
    observations.record_count,
    observations.invalid_record_count,
    observations.duplicate_count,
    observations.records_missing_required,
    observations.missing_fields,
    observations.unexpected_fields,
    observations.category_counts,
    baselines.baseline_count,
    contracts.things,
    contracts.window_minutes,
    contracts.known_fields,
    contracts.expected_categories,
    contracts.freshness_warn_above,
    contracts.freshness_fail_above,
    contracts.volume_warn_below,
    contracts.volume_fail_below,
    contracts.volume_warn_above,
    contracts.volume_fail_above,
    contracts.missing_field_warn_above,
    contracts.missing_field_fail_above,
    contracts.duplicate_warn_above,
    contracts.duplicate_fail_above
from {{ ref('fct_observations') }} as observations
inner join {{ ref('stg_contracts') }} as contracts using (feed_id)
left join {{ ref('stg_baselines') }} as baselines using (feed_id)
where observations.fetch_status = 'ok'
