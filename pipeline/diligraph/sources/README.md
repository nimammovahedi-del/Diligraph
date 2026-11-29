# Source modules

One module per data source. Each exposes the same three things so the build can run
them uniformly:

```python
SOURCE = {...}            # one row for the `source` table (source card)
def fetch(tmp_dir) -> dict[str, Path]      # download raw files; network only happens here
def load(con, paths, *, limit=None) -> dict  # read raw files, write rows, return counts
```

Rules:

- Standard library only.
- `load` must be idempotent: running it twice leaves the same rows (use upserts).
- `load` streams files; it never reads a whole bulk file into memory.
- Every `record` row carries an `official_url` that opens the official record.
- A source's own status wording goes into `record.status` unchanged.
- Names go through `diligraph.normalize.name_key` for `name_norm`.
- Entity ids come from `diligraph.db.stable_id("de", scheme, value)`.
- Sources never decide matches. They write `record` and `record_party` rows (and, for
  registries, `entity` rows); matching is a separate step.
- Tests use small fixture files under `tests/fixtures/<source>/` cut from real samples.

Flat record sources (`leie.py`, `violations.py`) share their database writes through
`_records.py` (same upsert, party-replacement and withdrawal rules as `echo.py`, plus a guard
that withdraws nothing when a full run saw under half of the live records). Their sources
publish no page per row, so `official_url` is the source's search page (LEIE) or dataset page
(FastDOL); each record's `extra_json["official_url_kind"]` says which.

## Aftermath FTC orders (`aftermath.py`, source `aftermath_ftc_orders`)

Reads the static export of the sister project Aftermath (contract v1:
`<base>/exports/v1/manifest.json` and `obligations.ndjson.gz`, one line per obligation).
The base URL is `DEFAULT_BASE_URL` unless the env var `AFTERMATH_EXPORT_URL` is set.
`fetch` and `load` both refuse an export whose `schema_version` is not "1" or whose file
sha256 differs from the manifest (`ExportError`).

- One `record` per FTC order (`native_id` = `order_id`, `record_type` = the export's
  `order` / `agreement` / `merger_remedy`), `official_url` = the FTC case page (the order PDF
  when the case page is missing), `amount_usd` NULL.
- `status` is built only from the export's status words: "Proposed order", or
  "41 obligations: 2 not_yet_due, 30 in_force, ..." in the export's vocabulary order; a null
  status (proposed order) is counted as "proposed". `extra_json` carries the Aftermath page
  URL, the counts by status and category, `min_confidence` and the manifest's `generated_at`.
- Parties: one per distinct respondent (name + role) that is an organisation. Natural
  persons are never stored: `individual_defendant` roles, names "individually / as an officer
  of", and names without an organisation word (`match.ORG_MARKERS`) are skipped and only
  counted (`stats["persons_skipped"]`).
- The build treats this collector as optional (`build.OPTIONAL_COLLECTORS`): if the export is
  unreachable or fails a check, the report records the error with `"optional": true` and the
  job does not fail.

## Company registers (`form5500.py`, `irs_eo.py`, `fdic.py`)

Three registers widen the entity table beyond GLEIF and EDGAR so that small and private firms,
nonprofits and banks named in agency records can be matched. They write `entity`,
`entity_name` and `entity_identifier` rows only (FDIC also `ownership_link`), through the shared
writer in `_register.py` (batched upserts, per-batch name/identifier diff as in `edgar.py`,
merged entities keep their merge). Names that are not clearly an organisation are skipped and
counted (`_register.person_reason`: the `_orgnames` organisation test, professional
designations such as "DDS", and `match.person_reason`). EINs are matching keys only; the export
never publishes them, and stats never print them. All three are optional collectors in
`build.py`.

- `dol_form5500`: Form 5500 plan sponsors, one entity per sponsor EIN (latest filing wins),
  multiemployer boards and direct filing entities left out; DBA name as a trading name; HQ from
  the location address, else the mailing address; `naics` from BUSINESS_CODE. The short-form
  file is read only when it can be fetched and its (unverified) columns are present.
- `irs_eo_bmf`: the four EO BMF region files, organisations with INCOME_CD 6 or more (gross
  receipts of $1M or more) that are not subordinates of a group exemption; `entity_kind`
  'nonprofit'.
- `fdic_institutions`: every FDIC-insured institution (open and closed) from the BankFind API,
  with `fdic_cert`, `rssd` and `lei` identifiers and prior names; its top holding company as a
  second entity (`rssd`) linked as `direct_parent` (ended for a closed institution).

`resolve.py` merges them into SEC/GLEIF entities (shared EIN, FDIC LEI, FDIC name + HQ city)
and Form 5500 sponsors into the exempt organisation with their EIN; `match.py` (rule:v7) keeps
same-place register namesakes from blocking a match and holds register-only matches that
contradict a party's own state at C.

## More registers (`cms_providers.py`, `fmcsa_census.py`, `wikidata_brands.py`)

Three more optional collectors in `build.REGISTER_COLLECTORS`, through the same `_register.py`
writer and person screening (`_register.trading_reason` is the DBA rule of form5500.py).

- `cms_providers`: Medicare-certified hospitals (CMS dataset xubh-q36u) and nursing homes
  (4pq5-n9py), one entity per CMS Certification Number (`ccn`). Nursing homes are listed under
  their legal business name with the facility name as a trading name; hospitals under the
  facility name. CSVs come from the CMS metastore index (datastore API pages as fallback). A
  nursing home whose legal business name is not clearly an organisation is skipped whole. The
  Ownership dataset is not read (no owner identifier or address; owners are often persons).
- `fmcsa_census`: active motor carriers with 20 or more power units (`usdot`), legal name and
  DBA, physical city/state/ZIP; officer names, phones and e-mail are never requested.
- `wikidata_brands`: English labels and aliases of listed Wikidata companies with an SEC CIK
  (P5531), as 'trading' names of the EXISTING SEC entity with that CIK; no entity is created.
  Tickers, legal names, single common words, parenthesised or web names, person-like names,
  names shared by several CIKs and names unrelated to the filer's own names are dropped.

`resolve.py` merges a CMS facility into the one SEC/GLEIF/IRS/5500 group with its legal-name key
at the same HQ state and city (`cms_name_place`); FMCSA has no merge rule. `match.py` (rule:v8)
treats CMS and FMCSA entities as register-only, and keeps a brand alias only when no other
canonical group carries its key (spaces ignored) and the entity's group has a ticker.
