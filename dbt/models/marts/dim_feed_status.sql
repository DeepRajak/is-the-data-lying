-- One row per feed in the contract: can it be trusted right now?
-- It starts from the contract, so a feed that was never checked still shows up, as unknown.

with newest as (

    select
        *,
        date_diff('second', hour + interval 1 hour, {{ run_time() }}) as seconds_since_hour_ended
    from {{ ref('fct_hour_status') }}
    qualify row_number() over (partition by feed_id order by hour desc) = 1

),

judged as (

    select
        contracts.*,
        newest.observation_id,
        newest.hour as last_hour,
        newest.seconds_since_hour_ended,
        newest.main_problem,
        newest.checks_passed,
        newest.checks_not_measured,
        case
            when newest.hour is null then 'unknown'
            when newest.seconds_since_hour_ended > contracts.max_age_hours * 3600 then 'unknown'
            else newest.status
        end as status
    from {{ ref('stg_contracts') }} as contracts
    left join newest using (feed_id)

)

select
    judged.feed_id,
    judged.feed_order,
    judged.feed_name,
    judged.description,
    judged.homepage,
    judged.unit,
    judged.status,
    case
        when judged.last_hour is null then
            'We have no recent checks of this feed, so we cannot say how it is'
        when judged.status = 'unknown' then
            'The last hour we checked ended ' || {{ say_duration('judged.seconds_since_hour_ended') }}
            || ' ago, so we cannot say how this feed is now'
        when judged.main_problem is not null then judged.main_problem
        when judged.checks_not_measured = 0 then 'All ' || judged.checks_passed || ' checks passed'
        else judged.checks_passed || ' of ' || (judged.checks_passed + judged.checks_not_measured)
            || ' checks passed; ' || judged.checks_not_measured || ' could not be measured'
    end as summary,
    judged.observation_id,
    judged.last_hour,
    -- From this moment on the judgement is too old to count, also for someone who left the page open
    judged.last_hour + interval 1 hour + judged.max_age_hours * interval 1 hour as valid_until,
    observations.observed_at as last_checked_at,
    observations.record_count,
    baselines.baseline_count,
    coalesce(baselines.baseline_note, 'No usual amount has been set for this feed') as baseline_note,
    volume.observed_value as volume_ratio,
    {{ run_time() }} as judged_at
from judged
left join {{ ref('fct_observations') }} as observations using (observation_id)
left join {{ ref('stg_baselines') }} as baselines
    on judged.feed_id = baselines.feed_id and baselines.valid_to = {{ end_of_time() }}
left join {{ ref('fct_check_results') }} as volume
    on judged.observation_id = volume.observation_id and volume.check_name = 'volume'
