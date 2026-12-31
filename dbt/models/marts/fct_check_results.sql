-- One row per observation and check, always all seven, so a check can never go missing unnoticed.

with scored as (

    select * from {{ ref('int_check_availability') }}
    union all by name
    select * from {{ ref('int_check_freshness') }}
    union all by name
    select * from {{ ref('int_check_volume') }}
    union all by name
    select * from {{ ref('int_check_categories') }}
    union all by name
    select * from {{ ref('int_check_completeness') }}
    union all by name
    select * from {{ ref('int_check_duplicates') }}
    union all by name
    select * from {{ ref('int_check_schema') }}

),

wanted as (

    select
        observations.observation_id,
        observations.feed_id,
        observations.hour,
        observations.fetch_status,
        checks.check_name,
        checks.check_label,
        checks.check_order
    from {{ ref('fct_observations') }} as observations
    cross join {{ ref('checks') }} as checks

)

select
    wanted.observation_id || '|' || wanted.check_name as check_result_id,
    wanted.observation_id,
    wanted.feed_id,
    wanted.hour,
    wanted.check_name,
    wanted.check_label,
    wanted.check_order,
    scored.observed_value,
    scored.warn_below,
    scored.fail_below,
    scored.warn_above,
    scored.fail_above,
    -- Only a failed read explains a check that was not scored. Anything else stays null, and the
    -- not_null test stops the build.
    case
        when scored.result is not null then scored.result
        when wanted.fetch_status != 'ok' then 'not_measured'
    end as result,
    case
        when scored.detail is not null then scored.detail
        when wanted.fetch_status != 'ok' then 'Not measured, because the feed could not be read'
    end as detail
from wanted
left join scored using (observation_id, check_name)
