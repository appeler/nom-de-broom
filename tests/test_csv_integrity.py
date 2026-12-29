"""Regression tests for the CSV reader and destination file."""

import csv
import os
import stat
from pathlib import Path

import pytest

from nom_de_broom import clean_csv, iter_clean_csv
from nom_de_broom.parsers import NameparserBackend


@pytest.mark.parametrize("existing", [False, True])
def test_late_failure_never_publishes_partial_rows(tmp_path, existing):
    class FailsAfterFirstChunk(NameparserBackend):
        calls = 0

        def parse_batch(self, items):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("second chunk")
            return super().parse_batch(items)

    src = tmp_path / "names.csv"
    src.write_text("Name\nJane Smith\nJosé García\n", encoding="utf-8")
    dst = tmp_path / "result.csv"
    if existing:
        dst.write_bytes(b"previous export\r\n")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    with pytest.raises(RuntimeError, match="second chunk"):
        clean_csv(src, dst, chunk_size=1, parser=FailsAfterFirstChunk())
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_invalid_parser_preserves_output(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text("Name\nGus Hall\n")
    dst = tmp_path / "result.csv"
    dst.write_bytes(b"previous")
    with pytest.raises(ValueError, match="Unknown parser"):
        clean_csv(src, dst, parser="invalid")
    assert dst.read_bytes() == b"previous"


@pytest.mark.parametrize("link", [Path.hardlink_to, Path.symlink_to])
def test_rejects_aliases_before_writing(tmp_path, link):
    src = tmp_path / "names.csv"
    original = b"Name\r\nGus Hall\r\n"
    src.write_bytes(original)
    dst = tmp_path / "alias.csv"
    link(dst, src)
    with pytest.raises(ValueError, match="different paths"):
        clean_csv(src, dst)
    assert src.samefile(dst)
    assert dst.read_bytes() == original


def test_preserves_source_fields_and_generated_values(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text(
        "Name,uniqid,ParsedID,FirstName,ParsedFirstName,Relation\n"
        "Jane Smith,009,old id,original,earlier,aunt\n"
    )
    dst = tmp_path / "result.csv"
    dst.write_bytes(b"previous")
    assert clean_csv(src, dst) == 1
    with dst.open(newline="") as stream:
        reader = csv.DictReader(stream)
        assert len(set(reader.fieldnames)) == len(reader.fieldnames)
        (row,) = reader
    (streamed,) = iter_clean_csv(src)
    assert row == {k: str(v) for k, v in streamed.items()}
    assert row["uniqid"] == "009"
    assert row["ParsedID"] == "old id"
    assert row["ParsedParsedID"] == "1"
    assert row["FirstName"] == "original"
    assert row["ParsedFirstName"] == "earlier"
    assert row["ParsedParsedFirstName"] == "JANE"
    assert row["Relation"] == "aunt"
    assert row["ParsedRelation"] == ""


def test_duplicate_source_headers_do_not_drop_data(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text("Name,Name\nJulia,Paula\n")
    dst = tmp_path / "result.csv"
    with pytest.raises(ValueError, match="Duplicate"):
        clean_csv(src, dst)
    assert not dst.exists()


def test_replace_failure_cleans_up(tmp_path, monkeypatch):
    src = tmp_path / "names.csv"
    src.write_text("Name\nJane Smith\n")
    dst = tmp_path / "result.csv"
    dst.write_bytes(b"previous")

    def fail_replace(self, target):
        assert self.parent == dst.parent
        assert target == dst
        assert b"JANE" in self.read_bytes()
        raise PermissionError("cannot replace")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(PermissionError, match="cannot replace"):
        clean_csv(src, dst)
    assert dst.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {src, dst}


def test_header_only_input_and_output_symlink(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text("Name,uniqid\n")
    dst = tmp_path / "result.csv"
    dst.write_text("previous")
    link = tmp_path / "latest.csv"
    link.symlink_to(dst)
    assert clean_csv(src, link) == 0
    assert link.is_symlink()
    with dst.open(newline="") as stream:
        (header,) = csv.reader(stream)
    assert header[:3] == ["Name", "uniqid", "ParsedID"]


def test_refuse_directory_as_destination(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text("Name\nJane Smith\n")
    with pytest.raises(ValueError, match="regular file"):
        clean_csv(src, tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX access modes")
def test_existing_export_keeps_access_mode(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("Name\nJane Smith\n", encoding="utf-8")
    destination = tmp_path / "output.csv"
    destination.write_text("previous\n", encoding="utf-8")
    destination.chmod(0o640)
    clean_csv(source, destination)
    assert stat.S_IMODE(destination.stat().st_mode) == 0o640


@pytest.mark.parametrize("regular_file", [False, True])
def test_bad_parent_never_redirects_export(tmp_path, regular_file):
    source = tmp_path / "input.csv"
    source.write_text("Name\nJane Smith\n")
    previous = tmp_path / "result.csv"
    previous.write_bytes(b"previous")
    parent = tmp_path / "invalid"
    if regular_file:
        parent.write_bytes(b"file")
    before = set(tmp_path.iterdir())
    with pytest.raises((NotADirectoryError, FileNotFoundError)):
        clean_csv(source, parent / ".." / previous.name)
    assert previous.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == before


def test_dangling_output_link_is_left_intact(tmp_path):
    source = tmp_path / "input.csv"
    source.write_text("Name\nJane Smith\n")
    link = tmp_path / "latest.csv"
    target = tmp_path / "missing.csv"
    link.symlink_to(target)
    with pytest.raises(FileNotFoundError):
        clean_csv(source, link)
    assert link.is_symlink()
    assert not target.exists()


@pytest.mark.parametrize(
    ("record", "error"),
    [
        ("Smith, Jane,001", ValueError),
        ('"Jane Smith,001\nAlex Jones,002', csv.Error),
    ],
)
def test_malformed_record_never_replaces_previous_export(tmp_path, record, error):
    src = tmp_path / "names.csv"
    src.write_text(f"Name,uniqid\nAlex Hall,000\n{record}\n")
    dst = tmp_path / "result.csv"
    dst.write_bytes(b"previous")
    with pytest.raises(error):
        clean_csv(src, dst, chunk_size=1)
    assert dst.read_bytes() == b"previous"
    assert set(tmp_path.iterdir()) == {src, dst}


def test_quoted_commas_newlines_and_empty_fields_survive(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text('Name,uniqid,Note\n"Smith, Jane",001,"a\nb"\nAlex Hall,002,\n')
    first, second = iter_clean_csv(src, chunk_size=1)
    assert (first["Name"], first["uniqid"], first["Note"]) == (
        "Smith, Jane",
        "001",
        "a\nb",
    )
    assert (second["uniqid"], second["Note"]) == ("002", "")
