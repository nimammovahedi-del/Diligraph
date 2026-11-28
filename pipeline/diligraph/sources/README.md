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
