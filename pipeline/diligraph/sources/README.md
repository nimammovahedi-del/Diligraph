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
