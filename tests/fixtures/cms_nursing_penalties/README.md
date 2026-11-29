# CMS nursing home penalties fixture

Cut from samples fetched on 2026-11-29 from data.cms.gov provider-data:

- `penalties_page_000.json`: the datastore API response to
  `datastore/query/g6vv-u9sr/0?limit=25`, unchanged (25 rows: 22 fines, 3 payment denials).
- `penalties.csv`: the same 25 rows written as CSV with the dataset schema's column
  descriptions as the header ("CMS Certification Number (CCN)", "City/Town", ...). The real CSV
  download was not sampled, so its header spelling is assumed; the loader matches either the API
  keys or these descriptions.
- `providers.csv`: the 5 provider rows of `datastore/query/4pq5-n9py/0?limit=5`, ten columns.
- `datasets_index.json`: three items (g6vv-u9sr, 4pq5-n9py, xubh-q36u) copied unchanged from
  `metastore/schemas/dataset/items?show-reference-ids=false`.
