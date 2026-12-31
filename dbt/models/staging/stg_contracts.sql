-- One row per feed in the contract. This is the only place where thresholds enter the project.
--
-- A limit that the contract does not set is null here, and means "this limit does not apply".

with contract as (

    select feeds
    from read_json(
        {{ build_file('contracts.json') }},
        format = 'unstructured',
        columns = {
            feeds: 'STRUCT(
                id VARCHAR,
                name VARCHAR,
                description VARCHAR,
                homepage VARCHAR,
                unit VARCHAR,
                window_minutes INTEGER,
                max_age_hours DOUBLE,
                known_fields VARCHAR[],
                expected_categories VARCHAR[],
                checks STRUCT(
                    freshness_seconds STRUCT(warn DOUBLE, fail DOUBLE),
                    volume_ratio_low STRUCT(warn DOUBLE, fail DOUBLE),
                    volume_ratio_high STRUCT(warn DOUBLE, fail DOUBLE),
                    missing_field_rate STRUCT(warn DOUBLE, fail DOUBLE),
                    duplicate_rate STRUCT(warn DOUBLE, fail DOUBLE)
                )
            )[]'
        }
    )

)

select
    feed.id as feed_id,
    feed_order,
    feed.name as feed_name,
    feed.description,
    feed.homepage,
    feed.unit,
    -- "events per hour" becomes "events", so that a sentence can say "2,638 events"
    regexp_extract(feed.unit, '^(.+?)( per | in |$)', 1) as things,
    feed.window_minutes,
    feed.max_age_hours,
    feed.known_fields,
    feed.expected_categories,
    feed.checks.freshness_seconds.warn as freshness_warn_above,
    feed.checks.freshness_seconds.fail as freshness_fail_above,
    feed.checks.volume_ratio_low.warn as volume_warn_below,
    feed.checks.volume_ratio_low.fail as volume_fail_below,
    feed.checks.volume_ratio_high.warn as volume_warn_above,
    feed.checks.volume_ratio_high.fail as volume_fail_above,
    feed.checks.missing_field_rate.warn as missing_field_warn_above,
    feed.checks.missing_field_rate.fail as missing_field_fail_above,
    feed.checks.duplicate_rate.warn as duplicate_warn_above,
    feed.checks.duplicate_rate.fail as duplicate_fail_above
from contract, unnest(contract.feeds) with ordinality as listed (feed, feed_order)
