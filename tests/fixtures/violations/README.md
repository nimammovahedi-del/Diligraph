# FastDOL cross-agency violations fixture

`multi_agency_violators.csv` mimics `multi_agency_violators.csv` of the Hugging Face dataset
`FastDOLz/cross-agency-federal-violations`. The header is the 20 columns the Hugging Face
dataset viewer lists for the file. The real CSV text was not downloaded; the values below
are the viewer's values written the way pandas `to_csv` would (`492110.0`, `False`, empty for
null), which is an assumption about the real text.

Real rows (values from the viewer's first 100 rows, November 2026): BRENNTAG PACIFIC INC.,
MOSAIC FERTILIZER, LLC, ALUMINUM SHAPES, LLC. (ZIP `8110`), 153952 - HOUSE OF RAEFORD FARMS,
INC. (leading numeric id), SET ENTERPRISES, INC.

Synthetic rows: QUORVANT PLASTICS LLC (for the match test; a second row with the same name,
city, state and ZIP is a duplicate key) and ZZTEST BADCELLS INC (cells that do not parse).
