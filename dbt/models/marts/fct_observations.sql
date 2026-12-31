-- One row per feed and hour: what our checker measured.
-- The raw files are read once, here. Everything below reads this table instead.

select * from {{ ref('stg_observations') }}
