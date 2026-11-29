# Diligently

Look up any company and see its whole corporate family in one place: who owns whom, plus
every public record tied to any member (recalls, inspections, regulator actions, court cases
and more) from official sources, each row linked to its official record, with dated ownership
so a record can be read against who owned the business at the time. A record is not proof of
wrongdoing.

The visible name lives in `pipeline/diligraph/config.py` (`PRODUCT`); the package, repository,
host names and other identifiers keep the earlier name `diligentic` / `diligraph` on purpose.

Diligently has three surfaces over the same data:

- **Company pages** (free): one page per corporate family.
- **Dossier**: a full cited report per family, written ahead of time in batches.
- **API, webhooks and MCP server**: the same records for software and AI assistants.

## How it works

Everything is built ahead of time. A scheduled GitHub Actions job fetches public data,
matches records to companies, and renders static files. Visitors only ever read files,
so page views cost no database reads.

```
sources -> pipeline (fetch, match, write, render) -> static files on Cloudflare
```

## Layout

| Path | What |
| --- | --- |
| `db/schema.sql` | Build database (SQLite), updated by the scheduled job |
| `db/runtime-d1.sql` | The only tables read at runtime (API keys, webhook subscriptions) |
| `pipeline/diligraph/` | Python pipeline, standard library only |
| `pipeline/diligraph/sources/` | One module per data source |
| `tests/` | Unit tests (`python -m unittest discover -s tests`) |
| `.github/workflows/` | CI and scheduled jobs |

## Rules the build enforces

- Every published record links to its official source.
- A match between a record and a company carries a grade (A to D). Only A and B appear on a
  company page; C is labelled as a possible match; D is never published.
- A source's own status wording is shown unchanged.
- The static site stays under 19,000 files, and no runtime query may read more than 10 rows.

## Running locally

```
python -m unittest discover -s tests -v
PYTHONPATH=pipeline python -m diligraph.sources.probe --out build/probe.json
```

Requests to SEC EDGAR need a declared contact. Set `SEC_CONTACT_EMAIL` in the environment.

Diligently reports what official records say. It is information, not legal advice.
