# DOJ Corporate Crime Case Database: saved list pages

Saved copies of the public DOJ Corporate Crime Case Database list pages
(https://www.justice.gov/corporate-crime/corporate-crime-case-database, `?page=N`), read by
`sources/doj_corporate_crime.py` beside the live pages and the Internet Archive copies.

One file per page, named `page-NN-YYYY-MM-DD.html` or `page-NN-YYYY-MM-DD.md`:

- `NN` is the page number as in the site's `?page=N`, counted from 00 (the first page is `page-00`).
- `YYYY-MM-DD` is the date the copy was saved. A file without a date (`page-NN.html`) is used
  only when no live copy of that page is stored.
- `.html` is the page's HTML as served (preferred: it is read with the same parser as the live
  pages). `.md` is a Markdown rendering of the page (case links as headings or list items with
  the "Federal Court:" and "District or Division:" labels, or a table with a header row).

When two files hold the same page, the one with the later date is used. A saved page is loaded
when it is newer than the stored live copy (or no live copy exists); a live copy younger than
seven days always wins.
