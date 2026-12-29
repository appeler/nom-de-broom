"""Core name cleaning, parsing, and streaming CSV functions."""

import csv
import os
import stat
from collections.abc import Iterable, Iterator
from contextlib import ExitStack
from dataclasses import replace
from itertools import islice
from pathlib import Path
from tempfile import NamedTemporaryFile

from nom_de_broom.hygiene import HygieneResult, normalize_raw_name
from nom_de_broom.hypocorisms import HypocorismTable, get_hypocorism_table
from nom_de_broom.models import CleanedName
from nom_de_broom.parsers import ParserBackend, resolve_parser

OUTPUT_COLUMNS = [
    "uniqid",
    "FirstName",
    "MiddleInitial/Name",
    "LastName",
    "RomanNumeral",
    "Title",
    "Suffix",
    "Relation",
    "Relative",
]


def _output_headers(source: list[str]) -> dict[str, str]:
    """Preserve source fields, even when a previous export supplied them."""
    if len(source) != len(set(source)):
        raise ValueError("Duplicate column names in the input CSV")
    names = {}
    for key in OUTPUT_COLUMNS:
        column = "ParsedID" if key == "uniqid" and key in source else key
        while column in source:
            column = "Parsed" + column
        names[key] = column
    return names


def _parse_unique(
    items: list[HygieneResult],
    backend: ParserBackend,
) -> list[CleanedName]:
    """Deduplicate identical parse inputs before calling backend.parse_batch.

    Keys on ``(item.cleaned, item.last_only)`` so variants that differ only in
    raw spacing or annotations are parsed (and billed on ML/LLM backends) once,
    while preserving each input's own nicknames, annotations, and org flag.
    """
    if not items:
        return []
    unique_items: list[HygieneResult] = []
    index_by_key: dict[tuple[str, bool], int] = {}
    positions: list[int] = []

    for item in items:
        key = (item.cleaned, item.last_only)
        idx = index_by_key.get(key)
        if idx is None:
            idx = len(unique_items)
            index_by_key[key] = idx
            unique_items.append(item)
        positions.append(idx)

    unique_parsed = backend.parse_batch(unique_items)
    results: list[CleanedName] = []
    for item, idx in zip(items, positions, strict=True):
        base = unique_parsed[idx]
        if (
            item.nicknames == unique_items[idx].nicknames
            and item.annotations == unique_items[idx].annotations
            and item.is_organization == unique_items[idx].is_organization
        ):
            result = base
        else:
            result = replace(
                base,
                nickname=", ".join(item.nicknames),
                annotations=item.annotations,
                is_organization=item.is_organization,
            )
        if (result.relation, result.relative) != (item.relation, item.relative):
            result = replace(result, relation=item.relation, relative=item.relative)
        results.append(result)
    return results


def clean_name(
    raw_name: str,
    *,
    parser: str | ParserBackend = "nameparser",
    split_joint: bool = True,
) -> list[CleanedName]:
    """Parse and normalize a raw name string into one or more CleanedName records."""
    backend = resolve_parser(parser)
    items = [
        h
        for h in normalize_raw_name(raw_name, split_joint=split_joint)
        if not h.is_placeholder and h.cleaned
    ]
    if not items:
        return []
    return _parse_unique(items, backend)


def clean_names(
    raw_names: Iterable[str],
    *,
    parser: str | ParserBackend = "nameparser",
    split_joint: bool = True,
) -> list[list[CleanedName]]:
    """Batch-clean an iterable of raw name strings in input order.

    Runs pre-parse hygiene across all inputs first, deduplicates identical
    normalized inputs so each unique string is parsed once, then reconstructs
    results in input order.
    """
    backend = resolve_parser(parser)
    flat_items: list[HygieneResult] = []
    counts: list[int] = []

    for raw in raw_names:
        items = [
            h
            for h in normalize_raw_name(raw, split_joint=split_joint)
            if not h.is_placeholder and h.cleaned
        ]
        counts.append(len(items))
        flat_items.extend(items)

    parsed_flat = _parse_unique(flat_items, backend)

    grouped: list[list[CleanedName]] = []
    offset = 0
    for count in counts:
        end = offset + count
        grouped.append(parsed_flat[offset:end])
        offset = end
    return grouped


def _checked_rows(reader: csv.DictReader) -> Iterator[dict[str, str]]:
    for row in reader:
        # DictReader puts surplus cells under None.
        if None in row:
            raise ValueError(
                f"CSV record ending on line {reader.line_num} has more fields "
                "than the header"
            )
        yield row


def iter_clean_csv(
    infile: str | Path,
    col: str = "Name",
    include_all: bool = False,
    *,
    parser: str | ParserBackend = "nameparser",
    split_joint: bool = True,
    canonicalize_nicknames: bool = False,
    hypocorisms: HypocorismTable | None = None,
    chunk_size: int = 10_000,
) -> Iterator[dict[str, str | int]]:
    """Yield rows in batches, storing one key per unique name when deduplicating."""
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")

    backend = resolve_parser(parser)
    table = (
        (hypocorisms if hypocorisms is not None else get_hypocorism_table())
        if canonicalize_nicknames
        else None
    )
    in_path = Path(infile)
    seen: set[tuple[str, str, str, str, str]] = set()
    rowid = 0

    with in_path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        if reader.fieldnames is None or col not in reader.fieldnames:
            raise KeyError(f"Column {col!r} not found in {in_path}")
        source_columns = list(reader.fieldnames)

        headers = _output_headers(source_columns)
        rows = _checked_rows(reader)

        while True:
            chunk = list(islice(rows, chunk_size))
            if not chunk:
                break
            parsed_groups = clean_names(
                (row.get(col) or "" for row in chunk),
                parser=backend,
                split_joint=split_joint,
            )
            for row, cleaned_list in zip(chunk, parsed_groups, strict=True):
                for cleaned in cleaned_list:
                    if not include_all:
                        key = cleaned.dedup_key
                        if table is not None:
                            key = (table.canonicalize(key[0]).lower(), *key[1:])
                        if key in seen:
                            continue
                        seen.add(key)
                    rowid += 1
                    parsed = cleaned.to_output_dict()
                    yield {
                        **{c: row.get(c) or "" for c in source_columns},
                        headers["uniqid"]: rowid,
                        **{headers[k]: v for k, v in parsed.items()},
                    }


def clean_csv(
    infile: str | Path,
    outfile: str | Path,
    col: str = "Name",
    include_all: bool = False,
    *,
    parser: str | ParserBackend = "nameparser",
    split_joint: bool = True,
    canonicalize_nicknames: bool = False,
    hypocorisms: HypocorismTable | None = None,
    chunk_size: int = 10_000,
) -> int:
    """Write a temporary CSV beside ``outfile`` and replace it only on success.

    Args:
        infile: Path to the input CSV file.
        outfile: Path to write the cleaned CSV file (must differ from ``infile``).
        col: Column name in ``infile`` containing raw names.
        include_all: If ``True``, keep duplicate names instead of deduplicating.
        parser: Parser backend name or instance.
        split_joint: If ``True``, split joint names like ``"John & Jane Smith"``.
        canonicalize_nicknames: If ``True``, canonicalize unambiguous nicknames
            when deduplicating.
        hypocorisms: Optional custom ``HypocorismTable`` (defaults to the
            packaged English/Spanish table when ``canonicalize_nicknames=True``).
        chunk_size: Number of CSV rows buffered per batch.

    Returns:
        Number of cleaned rows written to ``outfile``.

    Raises:
        KeyError: If ``col`` is not present in ``infile``.
        NotADirectoryError: If the output parent is a regular file.
        ValueError: If the chunk size is invalid, headers repeat, a row has extra
            fields, the paths identify the same file, or the destination is not
            a regular file.
    """
    if chunk_size < 1:
        raise ValueError("chunk_size must be at least 1")

    in_path = Path(infile)
    requested = Path(outfile)
    # Ask the filesystem to traverse ".." before normalizing the path.
    if not stat.S_ISDIR(requested.parent.stat().st_mode):
        raise NotADirectoryError(requested.parent)
    if requested.is_symlink():
        requested.stat()
        out_path = requested.resolve(strict=True)
    else:
        out_path = requested.parent.resolve(strict=True) / requested.name
    access_mode = None
    if out_path.exists():
        if in_path.samefile(out_path):
            raise ValueError("infile and outfile must be different paths")
        if not out_path.is_file():
            raise ValueError("outfile must be a regular file")
        if os.name == "posix":
            access_mode = out_path.stat().st_mode & 0o777

    with in_path.open(encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f, strict=True)
        if reader.fieldnames is None or col not in reader.fieldnames:
            raise KeyError(f"Column {col!r} not found in {in_path}")
        source_columns = list(reader.fieldnames)
        fieldnames = [*source_columns, *_output_headers(source_columns).values()]

    row_iter = iter_clean_csv(
        infile=in_path,
        col=col,
        include_all=include_all,
        parser=parser,
        split_joint=split_joint,
        canonicalize_nicknames=canonicalize_nicknames,
        hypocorisms=hypocorisms,
        chunk_size=chunk_size,
    )

    written = 0
    # A backend can fail after any chunk. Close the file before replacing
    # the destination so a failed flush also leaves the old export intact.
    with ExitStack() as cleanup:
        with NamedTemporaryFile(
            mode="w", dir=out_path.parent, encoding="utf-8", newline="", delete=False
        ) as output:
            pending = Path(output.name)
            cleanup.callback(pending.unlink, missing_ok=True)
            writer = csv.DictWriter(output, fieldnames=fieldnames)
            writer.writeheader()
            for out_row in row_iter:
                writer.writerow(out_row)
                written += 1
        if access_mode is not None:
            pending.chmod(access_mode)
        pending.replace(out_path)

    return written
