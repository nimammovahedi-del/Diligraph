# SEC EDGAR submissions fixture

`submissions.zip` mimics `https://www.sec.gov/Archives/edgar/daily-index/bulkdata/submissions.zip`.
Member names follow the real pattern (`CIK##########.json`, overflow files
`CIK##########-submissions-NNN.json`). JSON is written compactly; field names and shapes are
copied from the real filer files.

## Real members (copied unchanged from the 2026-11-28 samples; filings.recent trimmed to 5)

| Member | Filer |
| --- | --- |
| CIK0000012927.json | BOEING CO (2 tickers, EIN, no former names, no business zip code) |
| CIK0000072971.json | WELLS FARGO & COMPANY/MN (8 tickers, 2 former names) |
| CIK0000100493.json | TYSON FOODS, INC. (1 former name) |

## Synthetic members (every name starts with `SYNTHETIC FIXTURE`; CIKs 99900NN are not real)

Order in the zip is the order below, with the overflow member second (the `limit` test relies on it).

| Member | Why |
| --- | --- |
| CIK0000012927-submissions-001.json | Overflow file (holds a 10-K); must be skipped unread |
| CIK0009990001.json | Person: entityType other, insider owner, Forms 4 / SC 13G / 144 only |
| CIK0009990002.json | `... FAMILY LLC`, state of incorporation DE, Form 4 only: weak evidence, owner forms only |
| CIK0009990003.json | `... CAPITAL PARTNERS L.P.`, 13F-HR + SC 13G/A: kept on its name |
| CIK0009990004.json | Person who files 13F-HR, SC 13D/A and Form 4 (an individual manager) |
| CIK0009990005.json | Individual municipal advisor (MA-I only) |
| CIK0009990006.json | Foreign operating company: incorporation E9, business address K3, 20-F/6-K, EIN all zeros, LEI SYNTHFIXTURE00000008 (also in the GLEIF fixture), category with `<br>`, three former names, two sharing one name key |
| CIK0009990007.json | entityType investment (fund), N-CSR / NPORT-P |
| CIK0009990008.json | entityType other, Form D issuer, EIN with a hyphen, malformed LEI |
| CIK0009990009.json | Truncated JSON |
| CIK0009990010.json | Empty name |
| CIK0009990011.json | entityType other, no filings, insiderTransactionForIssuerExists = 1 |
| placeholder.txt | A member that is not a filer file |

Rebuild: the script that wrote the zip is not kept in the repo; the table above is complete.
Tests that need a changed filer copy this zip and rewrite single members on the fly.
