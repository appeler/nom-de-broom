"""Regression tests for reading and writing CSV files."""

import csv
from pathlib import Path

import pytest

from nom_de_broom import clean_csv, iter_clean_csv
from nom_de_broom.parsers import NameparserBackend


def test_late_failure_keeps_finished_rows(tmp_path):
    class FailsOnSecondChunk(NameparserBackend):
        calls = 0

        def parse_batch(self, items):
            self.calls += 1
            if self.calls == 2:
                raise RuntimeError("second chunk")
            return super().parse_batch(items)

    src = tmp_path / "names.csv"
    src.write_text("Name\nJane Smith\nJosé García\n", encoding="utf-8")
    dst = tmp_path / "result.csv"
    with pytest.raises(RuntimeError, match="second chunk"):
        clean_csv(src, dst, chunk_size=1, parser=FailsOnSecondChunk())
    with dst.open(encoding="utf-8", newline="") as stream:
        assert [row["Name"] for row in csv.DictReader(stream)] == ["Jane Smith"]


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


def test_messy_rows_do_not_stop_the_export(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text('Name,id,,\nJane Smith,1,,\n"Robert "Bob" Hall",2,,\nAl Fox,3,,,\n')
    dst = tmp_path / "result.csv"
    assert clean_csv(src, dst) == 3
    with dst.open(newline="") as stream:
        assert [row["id"] for row in csv.DictReader(stream)] == ["1", "2", "3"]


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


def test_repeated_blank_headers_preserve_each_value(tmp_path):
    src = tmp_path / "names.csv"
    src.write_text("Name,,,Column3\nJane Smith,A,B,C\n")
    dst = tmp_path / "result.csv"
    assert clean_csv(src, dst) == 1
    with dst.open(newline="") as stream:
        header, row = csv.reader(stream)
    assert row[:4] == ["Jane Smith", "A", "B", "C"]
    assert header[:4] == ["Name", "", "Column4", "Column3"]
    (record,) = iter_clean_csv(src)
    assert record[""] == "A"
    assert record["Column4"] == "B"
