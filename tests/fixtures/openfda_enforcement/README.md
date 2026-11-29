# openFDA enforcement fixture

`<category>_enforcement_0001.json.zip`: zips in the bulk-file shape (one JSON member holding
`{"meta": ..., "results": [...]}`) built from the first 4 drug, 3 device and 3 food recalls of
the API samples `api.fda.gov/<category>/enforcement.json?limit=10&sort=report_date:desc`
(2026-11-29), records unchanged. `download_index_cut.json` is the food enforcement entry of
`api.fda.gov/download.json`, unchanged. `drug_skip_404.json` is the API's answer at skip=20000.
