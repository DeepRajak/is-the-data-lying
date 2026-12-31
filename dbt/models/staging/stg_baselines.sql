-- One row per feed: the fixed "usual amount" that volume is compared with.

select
    feed.feed_id,
    feed.baseline_count,
    feed.note as baseline_note
from (
    select unnest(feeds) as feed
    from read_json(
        {{ build_file('baselines.json') }},
        format = 'unstructured',
        columns = {feeds: 'STRUCT(feed_id VARCHAR, baseline_count DOUBLE, note VARCHAR)[]'}
    )
)
