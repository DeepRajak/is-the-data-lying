-- Two periods that overlap would judge an hour twice, and one that ends before it starts, never.

{% for model in ['stg_limits', 'stg_baselines'] %}
select '{{ model }}' as model, feed_id, valid_from, valid_to
from {{ ref(model) }}
where valid_from >= valid_to
{{ "union all" if not loop.last }}
{% endfor %}
