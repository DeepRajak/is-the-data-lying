-- One row per stored observation.
--
-- The columns and types are written out, never detected. With detection, one odd file could change
-- a column's type for every feed, and times would be shifted into the time zone of this machine.

{% set columns = {
    "observation_id": "VARCHAR",
    "feed_id": "VARCHAR",
    "hour": "VARCHAR",
    "window_start": "VARCHAR",
    "window_end": "VARCHAR",
    "observed_at": "VARCHAR",
    "mode": "VARCHAR",
    "fetch_status": "VARCHAR",
    "http_status": "INTEGER",
    "error": "VARCHAR",
    "attempts": "INTEGER",
    "bytes_read": "BIGINT",
    "record_count": "BIGINT",
    "invalid_record_count": "BIGINT",
    "duplicate_count": "BIGINT",
    "records_missing_required": "BIGINT",
    "missing_fields": "STRUCT(field VARCHAR, missing_count BIGINT)[]",
    "unexpected_fields": "VARCHAR[]",
    "category_counts": "STRUCT(category VARCHAR, record_count BIGINT)[]",
    "source_published_at": "VARCHAR",
    "delay_seconds": "DOUBLE",
    "newest_record_at": "VARCHAR",
} %}

with raw as (

    -- An empty table with the right columns. Without it, a store that has no files yet would be an
    -- error, when it only means that every feed is unknown.
    select
        {%- for name, type in columns.items() %}
        null::{{ type }} as {{ name }},
        {%- endfor %}
        null::varchar as source_file
    where false

    union all by name

    select *
    from read_json(
        {{ build_file("raw/**/*.json") }},
        columns = {{ columns }},
        -- One object after another, however they are laid out
        format = 'unstructured',
        -- The folders are named feed=, date= and hour=. Trust what the file says, not where it is.
        hive_partitioning = false,
        allow_empty = true,
        filename = 'source_file'
    )

)

select
    observation_id,
    feed_id,
    {{ parse_utc("hour") }} as hour,
    {{ parse_utc("window_start") }} as window_start,
    {{ parse_utc("window_end") }} as window_end,
    {{ parse_utc("observed_at") }} as observed_at,
    mode,
    fetch_status,
    http_status,
    error,
    attempts,
    bytes_read,
    record_count,
    invalid_record_count,
    duplicate_count,
    records_missing_required,
    missing_fields,
    unexpected_fields,
    category_counts,
    {{ parse_utc("source_published_at") }} as source_published_at,
    delay_seconds,
    {{ parse_utc("newest_record_at") }} as newest_record_at,
    source_file
from raw
