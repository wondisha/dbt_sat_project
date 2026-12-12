{#-
  prod target : models land in the custom schema as-is  -> ANALYTICS.MARTS
  other targets: prefixed with the target schema         -> ANALYTICS.DEV_MARTS
  This keeps dev builds from ever overwriting production tables.
-#}
{% macro generate_schema_name(custom_schema_name, node) -%}
    {%- set default_schema = target.schema -%}
    {%- if custom_schema_name is none -%}
        {{ default_schema }}
    {%- elif target.name == 'prod' -%}
        {{ custom_schema_name | trim | upper }}
    {%- else -%}
        {{ default_schema }}_{{ custom_schema_name | trim | upper }}
    {%- endif -%}
{%- endmacro %}
