-- One row per feed and period: the limits of its checks. The only place where limits enter the project.
--
-- An hour is judged by the limits of its own time. Without the periods, changing a limit today would
-- also change what the page says about last month. A limit that is not set is null, and does not apply.

{% set checks = "STRUCT(
    freshness_seconds STRUCT(warn DOUBLE, fail DOUBLE),
    quiet_seconds STRUCT(warn DOUBLE, fail DOUBLE),
    volume_ratio_low STRUCT(warn DOUBLE, fail DOUBLE),
    volume_ratio_high STRUCT(warn DOUBLE, fail DOUBLE),
    missing_field_rate STRUCT(warn DOUBLE, fail DOUBLE),
    duplicate_rate STRUCT(warn DOUBLE, fail DOUBLE)
)" %}

with feeds as (

    select unnest(feeds) as feed
    from read_json(
        {{ build_file('contracts.json') }},
        format = 'unstructured',
        columns = {feeds: 'STRUCT(
            id VARCHAR,
            checks {{ checks }},
            earlier_checks STRUCT("until" VARCHAR, checks {{ checks }})[]
        )[]'}
    )

),

periods as (

    select feed.id as feed_id, feed.checks, {{ end_of_time() }} as valid_to
    from feeds
    union all
    select feed_id, earlier.checks, {{ parse_utc('earlier."until"') }} as valid_to
    from (select feed.id as feed_id, unnest(feed.earlier_checks) as earlier from feeds)

)

select
    feed_id,
    {{ valid_from() }} as valid_from,
    valid_to,
    checks.freshness_seconds.warn as freshness_warn_above,
    checks.freshness_seconds.fail as freshness_fail_above,
    checks.quiet_seconds.warn as quiet_warn_above,
    checks.quiet_seconds.fail as quiet_fail_above,
    checks.volume_ratio_low.warn as volume_warn_below,
    checks.volume_ratio_low.fail as volume_fail_below,
    checks.volume_ratio_high.warn as volume_warn_above,
    checks.volume_ratio_high.fail as volume_fail_above,
    checks.missing_field_rate.warn as missing_field_warn_above,
    checks.missing_field_rate.fail as missing_field_fail_above,
    checks.duplicate_rate.warn as duplicate_warn_above,
    checks.duplicate_rate.fail as duplicate_fail_above
from periods
