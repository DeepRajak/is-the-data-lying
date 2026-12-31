-- One row per incident: two or more checked hours in a row that were broken.
--
-- "In a row" means next to each other among the hours we checked. A short gap in our checking neither
-- starts nor ends an incident. After a long one we no longer know, so the incident stops there, and
-- trouble after the gap is a new incident. How long is too long is the feed's max_age_hours, the same
-- limit after which the page calls a feed unknown.

with hours as (

    select
        statuses.feed_id,
        statuses.hour,
        statuses.status,
        statuses.failed_checks,
        contracts.max_age_hours * interval 1 hour as longest_gap,
        lag(statuses.hour) over feed_hours as previous_hour,
        lead(statuses.hour) over feed_hours as next_hour,
        min(statuses.hour) over (partition by statuses.feed_id) as first_stored_hour
    from {{ ref('fct_hour_status') }} as statuses
    inner join {{ ref('stg_contracts') }} as contracts using (feed_id)
    window feed_hours as (partition by statuses.feed_id order by statuses.hour)

),

numbered as (

    select
        *,
        -- This count moves on at every hour that is not broken and after every long gap, so the
        -- broken hours that belong together share the same number
        count(*) filter (where status != 'broken' or hour - previous_hour > longest_gap)
            over (partition by feed_id order by hour) as run_number
    from hours

),

runs as (

    select
        feed_id,
        min(hour) as started_at,
        max(hour) + interval 1 hour as last_broken_until,
        -- The next checked hour. Null means that there is none yet.
        last(next_hour order by hour) as next_hour,
        any_value(longest_gap) as longest_gap,
        min(hour) = min(first_stored_hour) as started_before_history,
        count(*) as hours_broken,
        flatten(list(failed_checks)) as failed_checks
    from numbered
    where status = 'broken'
    group by feed_id, run_number
    having count(*) >= 2

),

judged as (

    select
        *,
        coalesce(next_hour + interval 1 hour, {{ run_time() }}) - last_broken_until > longest_gap as lost_track
    from runs

)

select
    judged.feed_id || '|' || strftime(judged.started_at, '%Y-%m-%dT%H:%M:%SZ') as incident_id,
    judged.feed_id,
    judged.started_at,
    -- Null while it is still going on
    case when judged.lost_track then judged.last_broken_until else judged.next_hour end as ended_at,
    not judged.lost_track as end_is_known,
    judged.started_before_history,
    judged.hours_broken,
    -- Each failed check once, in the order the checks are listed in
    (
        select list(checks.check_name order by checks.check_order)
        from {{ ref('checks') }} as checks
        where list_contains(judged.failed_checks, checks.check_name)
    ) as failed_checks
from judged
