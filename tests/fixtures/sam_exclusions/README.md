# SAM.gov exclusions fixture

`exclusions_extract.zip` mimics the answer of
`https://api.sam.gov/data-services/v1/extracts?fileType=EXCLUSION`: a zip holding one CSV
`SAM_Exclusions_Public_Extract_V2_26332.CSV` with the real 31-column header, every field
quoted, UTF-8, LF line ends (as in the 600,000-byte sample of 2026-11-28).

The sample's rows are all Individual rows, so the 8 Firm rows here are the first 8 Firm entries
of the search API sample (`/entity-information/v4/exclusions?classification=Firm`), written in
the extract's columns (names, addresses, UEI, CAGE, agency code, type, comments, dates as
YYYY-MM-DD); their `SAM Number` values are placeholders. The last one's termination date is set
to `Indefinite`.

Synthetic rows (invented names, `ZZTEST` for people): one Individual, one Firm named like a
person (`Zztest Personthree`), one Firm with First/Last filled, one Vessel (all never stored),
and one foreign firm `ACME OVERSEAS TRADING CO., LTD.` with a past termination date.

`api_page_0000.json`: the search API sample cut to its first 4 entities (well-formed JSON), as
the fallback path writes it.
