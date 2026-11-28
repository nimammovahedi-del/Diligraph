# GLEIF fixtures

Cut from the 2026-11-28 golden-copy samples. Headers are the real headers, unchanged
(`lei2.csv` 338 columns, `rr.csv` 54 columns). The tests zip these files on the fly to
exercise the zip path, and also load them as bare CSVs.

## lei2.csv

Real rows (17, copied verbatim): 001GPB6A9XPE8XJICC14, 004L5FPTUREIWK9T2N63,
01ERPZV3DOLNXY2MLB90, 01J4SO3XTWZF4PP38209, 01KWVG908KE7RKPTNP46, 01YA4M3ZQ45K0V190G80,
01370W6ZIY66KQ4J3570, 2549000BD5WFB59HXI51, 254900B92SI7Z0T6L467, 010PWNH4K3BLIC3I7R03,
01TRDHWDCL69YP41S025, 020BQJXAXCZNLKIN7326, 00TR8NKAEL48RGTZEW89, 029200098C3K8BI2D551,
254900VW3826B4ISLF95, 2549009KN3N5RX3BSF04, 2138001K86DL9VBFNW13.

SYNTHETIC rows (13, every legal name starts with `SYNTHETIC FIXTURE`; addresses are fake):

| LEI | Why |
| --- | --- |
| Q774KI4AW80FHFW33O61 | US parent for the real Libertyville Bank rr rows (real LEI, fake record) |
| 5493000HPQ4D2RZ79739 | US parent for the real Trustmark Bank rr rows (real LEI, fake record) |
| LORM1GNEU1DKEW527V90 | US ultimate parent of the real RGA Ireland rr row (real LEI, fake record) |
| NZKGWYDO5O20EZTLPF09 | Irish direct parent of RGA Ireland: kept only through a second hop |
| 549300COKYB5EGSU1838 | Canadian parent of Desjardins: in a component with no US entity, not kept |
| 5493001Z012YSB2A0K51 | Luxembourg manager of a US fund: kept via IS_FUND-MANAGED_BY |
| 549300NIVXF92ZIOVW61 | Survivor named by the real DUPLICATE Stanbic record (successor test) |
| SYNTHFIXTURE00000008 | Trading, alternative-language, former and empty-key names; inactive; successor absent from file |
| SYNTHFIXTURE00000009 | Only LEI, legal name and jurisdiction filled |
| SYNTHFIXTURE00000010 | Truncated row: only the first two columns exist |
| SYNTHFIXTURE00000011 | Registration status ANNULLED (must be skipped) |
| SYNTHFIXTURE00000012 | Entity category BRANCH, linked by IS_INTERNATIONAL_BRANCH_OF |
| SYNTHFIXTURE00000013 | Entity category RESIDENT_GOVERNMENT_ENTITY |

## rr.csv

Real rows (12, verbatim): every relationship record whose start node begins with 001GPB,
00EHHQ, 010PWN, 01ERPZ, 01J4SO, 01TRDH or 020BQJ.

SYNTHETIC rows (6, the last six lines):

1. Hutchin Hill -> LORM..., INACTIVE, accounting period listed before a relationship period with an end date.
2. Wells Fargo Plaza -> Q774..., INACTIVE, relationship period without an end date (end comes from LastUpdateDate).
3. SYNTHFIXTURE00000012 IS_INTERNATIONAL_BRANCH_OF LORM...
4. End node type NATURAL_PERSON (must be skipped).
5. SYNTHFIXTURE00000010 (truncated row) -> SYNTHFIXTURE00000009 (sparse row), no periods.
6. Trustmark -> LORM..., registration status ANNULLED (must be skipped).

Rebuild: the script that cut these is not kept in the repo; the lists above are complete.
