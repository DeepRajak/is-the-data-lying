-- One row per feed in the contract: what it is called and what it should contain.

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
                expected_categories VARCHAR[]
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
    feed.expected_categories
from contract, unnest(contract.feeds) with ordinality as listed (feed, feed_order)
