Cut from the justice.gov press release API samples fetched 2026-11-28.

- `page_0000.json`: the `metadata` block and four `results` of
  `press_releases.json?pagesize=50&sort=date&direction=DESC&fields=title,date,url,uuid,component,topic,number`
  as returned (one with `topic` as the empty string). No headline names an organisation.
- `page_0001.json`: seven results of `...&page=1` (full call) reduced to the same seven fields. The
  titles of the first four were REPLACED by invented headlines with invented names (Ambersley
  Widgets Inc., Tesk Logistics LLC, Orrvale Health Services, LLC, the person Quintus Marlow), because
  none of the 150 sampled releases names an organisation; everything else is as returned. The
  first result is repeated at the end (page drift while paging).
