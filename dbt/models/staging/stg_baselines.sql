-- One row per feed and period: the "usual amount" that the volume of an hour is compared with.
-- Like the limits, a new baseline holds from when it was measured and leaves the past alone.

with feeds as (

    select unnest(feeds) as feed
    from read_json(
        {{ build_file('baselines.json') }},
        format = 'unstructured',
        columns = {feeds: 'STRUCT(
            feed_id VARCHAR,
            baseline_count DOUBLE,
            note VARCHAR,
            earlier STRUCT("until" VARCHAR, baseline_count DOUBLE, note VARCHAR)[]
        )[]'}
    )

),

periods as (

    select feed.feed_id, feed.baseline_count, feed.note, {{ end_of_time() }} as valid_to
    from feeds
    union all
    select feed_id, earlier.baseline_count, earlier.note, {{ parse_utc('earlier."until"') }} as valid_to
    from (select feed.feed_id, unnest(feed.earlier) as earlier from feeds)

)

select
    feed_id,
    {{ valid_from() }} as valid_from,
    valid_to,
    baseline_count,
    note as baseline_note
from periods
