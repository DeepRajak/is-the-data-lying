-- One row per feed and hour: the seven results boiled down to one status.
--
-- An hour in which we could not reach the feed only counts as broken if the hour before or after it
-- was the same. One failed connection is as likely to be ours as the feed's.

with hours as (

    select
        observation_id,
        feed_id,
        hour,
        fetch_status = 'unreachable' as is_unreachable,
        coalesce(lag(fetch_status) over feed_hours = 'unreachable', false)
            or coalesce(lead(fetch_status) over feed_hours = 'unreachable', false) as is_confirmed
    from {{ ref('fct_observations') }}
    window feed_hours as (partition by feed_id order by hour)

),

results as (

    select
        observation_id,
        count(*) filter (where result = 'fail') as fails,
        count(*) filter (where result = 'warn') as warnings,
        count(*) filter (where result = 'pass') as checks_passed,
        count(*) filter (where result = 'not_measured') as checks_not_measured,
        coalesce(list(check_name order by check_order) filter (where result = 'fail'), []) as failed_checks,
        -- What to tell the reader first: fails, or warnings if nothing failed, in the order the
        -- checks are listed. Two at most, because one alone can hide the interesting half (a low
        -- count AND a kind of record that vanished), and more would no longer be a summary.
        coalesce(
            array_to_string((list(detail order by check_order) filter (where result = 'fail'))[1:2], '. '),
            array_to_string((list(detail order by check_order) filter (where result = 'warn'))[1:2], '. ')
        ) as main_problem
    from {{ ref('fct_check_results') }}
    group by observation_id

)

select
    hours.observation_id,
    hours.feed_id,
    hours.hour,
    case
        when hours.is_unreachable and not hours.is_confirmed then 'suspicious'
        when results.fails > 0 then 'broken'
        when results.warnings > 0 then 'suspicious'
        else 'healthy'
    end as status,
    results.checks_passed,
    results.checks_not_measured,
    results.failed_checks,
    results.main_problem || case
        when hours.is_unreachable and not hours.is_confirmed
            then '. This is one hour only, so it may have been a hiccup'
        else ''
    end as main_problem
from hours
inner join results using (observation_id)
