# CLI & streaming CSV

Large donor tables and voter rolls (1M–10M+ rows) should never be buffered
entirely in memory. Both the `nom-de-broom` CLI and the Python CSV helpers
stream input in bounded chunks (`chunk_size=10_000` by default).

## Command line

```bash
nom-de-broom names.csv -o cleaned_names.csv
```

Options:

```text
  -h, --help            show this help message and exit
  -o, --out OUTFILE     Output CSV file path (default: cleaned_names.csv)
  -c, --column COLUMN   Column name in the CSV containing names (default: Name)
  -a, --all             Export all names without deduplicating
  -p, --parser {nameparser,parsernaam}
                        Parser backend to use (default: nameparser)
  --no-split-joint      Keep joint names containing '&' or '/' as a single record
  -V, --version         Show program version and exit
```

## Python streaming API

- **`clean_csv(infile, outfile, ...)`** reads `infile`
  in chunks of `chunk_size` rows and returns the number of rows written (`int`).
  Pass `include_all=True` (`--all`) for strictly `O(chunk_size)` memory.
  Default deduplication retains `O(unique keys)` seen tuples in memory.
- **`iter_clean_csv(infile, ...)`** yields cleaned row dictionaries lazily one
  at a time for custom downstream pipelines.

```python
from nom_de_broom import clean_csv, iter_clean_csv

rows_written = clean_csv(
    "voters.csv",
    "voters_cleaned.csv",
    col="Name",
    canonicalize_nicknames=True,
    chunk_size=10_000,
)

for row in iter_clean_csv("voters.csv", col="Name"):
    ...
```

## Files and column names

The command and `clean_csv` write a temporary file in the destination directory.
They replace the destination only after the last row is written and the file
closes successfully. The input and output must be different files, even if
they have different paths. An output symlink must point to an existing file. The cleaner
replaces the target and leaves the link intact. On POSIX systems, an existing destination keeps its
read, write and execute permission bits. New exports are private to their
owner. Replacement creates a new file, so ownership and custom access
control lists may change.

Each input header must be unique. Both CSV helpers use Python's strict CSV
reader. They fill missing trailing fields with empty strings.
For example, under `Name,uniqid`, write `"Smith, Jane",001` to keep the comma
inside the name or `Jane Smith,` to leave the ID empty. An unquoted extra
comma that adds a field or an unterminated quote stops the export and leaves
the previous file intact.

Both CSV helpers keep the source columns.
If an input column has the same name as a generated field, the generated
field gains a `Parsed` prefix until its name is unique. If the input has a
`uniqid`, generated row numbers start with the heading `ParsedID`.

| Name | uniqid | FirstName | ParsedID | ParsedFirstName |
| --- | --- | --- | --- | --- |
| Jane Smith | 009 | Jane | 1 | JANE |

This example shows selected columns. With `--all`, the cleaner keeps duplicate
names as separate rows and numbers them individually.

## Relatives in CSV output

Two columns, `Relation` and `Relative`, accompany the parsed name. Given these
two records, the default CSV cleaner writes both:

| Name | FirstName | LastName | Relation | Relative |
| --- | --- | --- | --- | --- |
| Manoj Kumar S/o Swai Singh | MANOJ | Kumar | son of | Swai Singh |
| Manoj Kumar S/o Keshar Dev | MANOJ | Kumar | son of | Keshar Dev |

Deduplication includes the relationship and the relative's name, ignoring case
and repeated spaces. An unlabeled record stays distinct from a labeled record.
Use `--all` to retain repeated input records as well.
If a source already has a `Relation` or `Relative` column, its values are
preserved. The corresponding generated column gains a `Parsed` prefix until
its heading is unique, for example `ParsedRelative`.
