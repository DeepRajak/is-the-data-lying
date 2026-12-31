{#- Small pieces of the sentences that the public page shows. -#}


{#- "1 event", "2,638 events". `things` is a plural noun. -#}
{% macro say_count(amount, things) -%}
    case
        when {{ amount }} = 1 then '1 ' || regexp_replace({{ things }}, 's$', '')
        else format('{:,}', ({{ amount }})::bigint) || ' ' || {{ things }}
    end
{%- endmacro %}


{#-
    "about 2%". Rounding must never turn "almost none" into 0% or "almost all" into 100%,
    so values next to those two get one decimal place, or words when even that would round away.
-#}
{% macro say_percent(ratio) -%}
    case
        when {{ ratio }} in (0, 1) then ({{ ratio }} * 100)::bigint || '%'
        when {{ ratio }} < 0.001 then 'less than 0.1%'
        when {{ ratio }} > 0.999 and {{ ratio }} < 1 then 'more than 99.9%'
        when {{ ratio }} > 1 and {{ ratio }} < 1.001 then 'just over 100%'
        when round({{ ratio }} * 100) in (0, 100) then format('about {:.1f}%', {{ ratio }} * 100)
        else format('about {:,}%', round({{ ratio }} * 100)::bigint)
    end
{%- endmacro %}


{#-
    "5 minutes 12 seconds", using the two largest units. One unit is not enough: 1,801 seconds
    would read "30 minutes", which is exactly the limit it has just gone over.
-#}
{% macro say_duration(seconds) -%}
    {%- set whole = "floor(" ~ seconds ~ ")::bigint" -%}
    {%- set parts = [
        (whole ~ " // 86400", "days"),
        (whole ~ " // 3600 % 24", "hours"),
        (whole ~ " // 60 % 60", "minutes"),
        (whole ~ " % 60", "seconds"),
    ] -%}
    case
        when {{ seconds }} < 1 then 'less than a second'
        else array_to_string(
            [part for part in [
                {%- for amount, unit in parts %}
                case when {{ amount }} > 0 then {{ say_count(amount, "'" ~ unit ~ "'") }} end
                {%- if not loop.last %},{% endif %}
                {%- endfor %}
            ] if part is not null][1:2],
            ' '
        )
    end
{%- endmacro %}


{#- "a", "a or b", "a, b or c" -#}
{% macro say_list(names, last_word) -%}
    case
        when len({{ names }}) < 2 then {{ names }}[1]
        else array_to_string({{ names }}[1:-2], ', ') || ' {{ last_word }} ' || {{ names }}[-1]
    end
{%- endmacro %}
