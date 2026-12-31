-- Everything the checks compare, side by side: what we measured, the usual amount and the limits.
-- Only hours we managed to read are here, because a failed read leaves nothing else to judge.

select
    observations.observation_id,
    observations.feed_id,
    observations.delay_seconds,
    case when observations.newest_record_at is not null then
        -- Clocks differ a little, so something fresh can seem to come from the future
        greatest(date_diff('second', observations.newest_record_at, observations.observed_at), 0)
    end as quiet_seconds,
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
    limits.freshness_warn_above,
    limits.freshness_fail_above,
    limits.quiet_warn_above,
    limits.quiet_fail_above,
    limits.volume_warn_below,
    limits.volume_fail_below,
    limits.volume_warn_above,
    limits.volume_fail_above,
    limits.missing_field_warn_above,
    limits.missing_field_fail_above,
    limits.duplicate_warn_above,
    limits.duplicate_fail_above
from {{ ref('fct_observations') }} as observations
inner join {{ ref('stg_contracts') }} as contracts using (feed_id)
-- The limits and the usual amount of the hour's own time
inner join {{ ref('stg_limits') }} as limits
    on observations.feed_id = limits.feed_id
    and observations.hour >= limits.valid_from and observations.hour < limits.valid_to
left join {{ ref('stg_baselines') }} as baselines
    on observations.feed_id = baselines.feed_id
    and observations.hour >= baselines.valid_from and observations.hour < baselines.valid_to
where observations.fetch_status = 'ok'
