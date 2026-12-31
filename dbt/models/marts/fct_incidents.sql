-- One row per incident: two or more checked hours in a row that were broken.
--
-- "In a row" means next to each other among the hours we checked. An hour we did not check is not
-- in this data at all, so a gap neither starts nor ends an incident.

with hours as (

    select
        feed_id,
        hour,
        status,
        failed_checks,
        -- Every hour that is not broken moves this count on, so all the broken hours between two
        -- better ones share the same number
        count(*) filter (where status != 'broken') over (partition by feed_id order by hour) as run_number,
        lead(hour) over (partition by feed_id order by hour) as next_checked_hour,
        min(hour) over (partition by feed_id) as first_stored_hour
    from {{ ref('fct_hour_status') }}

),

runs as (

    select
        feed_id,
        run_number,
        min(hour) as started_at,
        -- The hour after the last broken one. Null means there is none yet: the incident is still open.
        last(next_checked_hour order by hour) as ended_at,
        min(hour) = min(first_stored_hour) as started_before_history,
        count(*) as hours_broken,
        flatten(list(failed_checks)) as failed_checks
    from hours
    where status = 'broken'
    group by feed_id, run_number
    having count(*) >= 2

)

select
    runs.feed_id || '|' || strftime(runs.started_at, '%Y-%m-%dT%H:%M:%SZ') as incident_id,
    runs.feed_id,
    runs.started_at,
    runs.ended_at,
    runs.started_before_history,
    runs.hours_broken,
    -- Each failed check once, in the order the checks are listed in
    (
        select list(checks.check_name order by checks.check_order)
        from {{ ref('checks') }} as checks
        where list_contains(runs.failed_checks, checks.check_name)
    ) as failed_checks
from runs
