"""Tests for profiler.py — one small inline CSV via the tmp_path fixture."""

import io

import pandas as pd
import pytest

from profiler import profile_csv, infer_type, load_csv

SAMPLE = """name,age,city,score,active,joined
Alice,30,Irvine,95.5,yes,2024-01-15
Bob,,Irvine,80.0,no,2024-02-01
Carol,25,Newport,9999.0,yes,2024-01-20
Dave,30,Irvine,88.0,yes,2024-03-10
Bob,,Irvine,80.0,no,2024-02-01
"""


@pytest.fixture
def sample_csv(tmp_path):
    path = tmp_path / "sample.csv"
    path.write_text(SAMPLE)
    return path


def _col(profile, name):
    return next(c for c in profile["columns"] if c["name"] == name)


def test_shape_and_duplicates(sample_csv):
    p = profile_csv(sample_csv)
    assert p["n_rows"] == 5
    assert p["n_columns"] == 6
    assert p["duplicate_rows"] == 1


def test_null_pct(sample_csv):
    assert _col(profile_csv(sample_csv), "age")["null_pct"] == 40.0


def test_header_only_csv_reports_zero_null_pct(tmp_path):
    # a file with headers and no rows used to report "Null: nan%"
    for col in profile_csv(pd.DataFrame(columns=["name", "age"]))["columns"]:
        assert col["null_pct"] == 0.0
    path = tmp_path / "empty.csv"
    path.write_text("name,age\n")
    for col in profile_csv(path)["columns"]:
        assert col["null_pct"] == 0.0


def test_inferred_types(sample_csv):
    got = {c["name"]: c["inferred_type"] for c in profile_csv(sample_csv)["columns"]}
    assert got == {
        "name": "string",
        "age": "int",
        "city": "string",
        "score": "float",
        "active": "bool",
        "joined": "date",
    }


def test_top_values_low_cardinality(sample_csv):
    city = _col(profile_csv(sample_csv), "city")
    assert city["n_unique"] == 2
    assert city["top_values"][0] == ("Irvine", 4)


def test_top_values_skipped_for_high_cardinality(tmp_path):
    path = tmp_path / "wide.csv"
    path.write_text("id\n" + "\n".join(str(i) for i in range(30)))
    col = profile_csv(path)["columns"][0]
    assert col["top_values"] is None


def test_outliers_iqr(sample_csv):
    score = _col(profile_csv(sample_csv), "score")
    assert score["outliers"]["count"] == 1
    assert score["outliers"]["pct"] == 20.0


def test_outliers_none_for_non_numeric(sample_csv):
    assert _col(profile_csv(sample_csv), "name")["outliers"] is None


def test_infer_type_empty_column():
    assert infer_type(pd.Series([None, None], dtype=object)) == "empty"


def test_profile_accepts_dataframe(sample_csv):
    df = pd.read_csv(sample_csv)
    p = profile_csv(df)
    assert p["n_rows"] == 5
    assert p["duplicate_rows"] == 1
    assert p["path"] is None  # no source given, none reported


def test_profile_dataframe_with_path_override(sample_csv):
    df = pd.read_csv(sample_csv)
    p = profile_csv(df, path="sample.csv")
    assert p["path"] == "sample.csv"
    assert p["n_rows"] == 5


def _names(path):
    return [c["name"] for c in profile_csv(path)["columns"]]


def test_semicolon_separated(tmp_path):
    path = tmp_path / "semi.csv"
    path.write_text("name;age\nAlice;30\nBob;25\n")
    assert _names(path) == ["name", "age"]


def test_pipe_separated(tmp_path):
    path = tmp_path / "pipe.csv"
    path.write_text("name|age\nAlice|30\nBob|25\n")
    assert _names(path) == ["name", "age"]


def test_quoted_field_containing_pipe(tmp_path):
    path = tmp_path / "pipe.csv"
    path.write_text('name|note\nAlice|"x|y"\n')
    p = profile_csv(path)
    assert [c["name"] for c in p["columns"]] == ["name", "note"]
    assert _col(p, "note")["top_values"][0] == ("x|y", 1)


def test_tab_separated(tmp_path):
    path = tmp_path / "tabs.tsv"
    path.write_text("name\tage\nAlice\t30\nBob\t25\n")
    assert _names(path) == ["name", "age"]


@pytest.mark.parametrize("sep", [";", "\t", "|"])
def test_commas_in_later_rows_do_not_change_the_delimiter(tmp_path, sep):
    text = f"name{sep}note\nAlice{sep}plain\nBob{sep}one, two\n"
    path = tmp_path / "notes.csv"
    path.write_text(text)
    expected = pd.DataFrame({"name": ["Alice", "Bob"], "note": ["plain", "one, two"]})
    for source in (path, io.StringIO(text), io.BytesIO(text.encode())):
        pd.testing.assert_frame_equal(load_csv(source), expected)
    assert profile_csv(path) == profile_csv(expected, path=str(path))


def test_header_probe_rewinds_to_the_original_stream_position():
    source = io.StringIO("skip\nname;note\nAlice;plain\nBob;one, two\n")
    source.readline()
    assert load_csv(source)["note"].tolist() == ["plain", "one, two"]


def test_single_column_stays_single(tmp_path):
    # sniffing this directly would split on a letter; it must stay one column
    path = tmp_path / "one.csv"
    path.write_text("name\nAlice\nBob\nCarol\n")
    assert _names(path) == ["name"]


def test_chunked_matches_in_memory(sample_csv, monkeypatch):
    # force several chunks, then the chunked profile must equal the
    # in-memory one exactly — same shape, duplicates, and per-column stats
    import profiler

    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    chunked = profile_csv(sample_csv)
    df = pd.read_csv(sample_csv)
    whole = profile_csv(df, path=str(sample_csv))
    assert chunked == whole


def test_chunked_high_cardinality_matches_in_memory(tmp_path, monkeypatch):
    # an id-like column: many distinct values (so top_values is None),
    # plus an outlier split across chunk boundaries — exercises the
    # counter-derived stats the small sample never reaches
    import profiler

    path = tmp_path / "wide.csv"
    rows = "\n".join(f"{i},{i * 10}" for i in range(50)) + "\n999999,9999990\n"
    path.write_text("id,val\n" + rows)
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    chunked = profile_csv(path)
    df = pd.read_csv(path)
    whole = profile_csv(df, path=str(path))
    assert chunked == whole


def test_chunked_semicolon_separated(tmp_path, monkeypatch):
    import profiler

    path = tmp_path / "semi.csv"
    path.write_text("name;age\nAlice;30\nBob;25\nAlice;30\n")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    p = profile_csv(path)
    assert p["n_rows"] == 3
    assert p["duplicate_rows"] == 1
    assert [c["name"] for c in p["columns"]] == ["name", "age"]


def test_chunked_pipe_separated(tmp_path, monkeypatch):
    import profiler

    path = tmp_path / "pipe.csv"
    path.write_text("name|age\nAlice|30\nBob|25\nAlice|30\n")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    p = profile_csv(path)
    assert p["n_rows"] == 3
    assert p["duplicate_rows"] == 1
    assert [c["name"] for c in p["columns"]] == ["name", "age"]


def test_chunked_header_only_file(tmp_path, monkeypatch):
    import profiler

    path = tmp_path / "empty.csv"
    path.write_text("name,age\n")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    p = profile_csv(path)
    assert p["n_rows"] == 0
    assert [c["inferred_type"] for c in p["columns"]] == ["empty", "empty"]


def test_chunked_empty_file_raises(tmp_path, monkeypatch):
    import profiler
    from pandas.errors import EmptyDataError

    path = tmp_path / "zero.csv"
    path.write_text("")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    with pytest.raises(EmptyDataError):
        profile_csv(path)


def test_chunked_mixed_type_column_matches_in_memory(tmp_path, monkeypatch):
    # pandas infers dtypes per chunk: the all-numeric first chunk
    # yields int 30, the chunk holding "unknown" yields str "30".
    # Counted raw, the two never merged — duplicate_rows undercounted,
    # n_unique inflated, and top_values listed ("30", 1) twice
    import profiler

    path = tmp_path / "mixed.csv"
    path.write_text("age\n30\n25\n30\nunknown\n25\n")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    chunked = profile_csv(path)
    whole = profile_csv(pd.read_csv(path), path=str(path))
    assert chunked == whole
    assert chunked["duplicate_rows"] == 2
    assert chunked["columns"][0]["n_unique"] == 3


def test_chunked_int_column_with_nulls_only_in_other_chunks(tmp_path, monkeypatch):
    # an integer column whose missing values all fall in their own
    # chunk: no chunk ever produced a float key, so the top value
    # rendered "1" where the whole-file (float64) profile says "1.0"
    import profiler

    path = tmp_path / "sparse.csv"
    path.write_text("a,b\nx,\nx,\ny,1\n")
    monkeypatch.setattr(profiler, "CHUNK_ROWS", 2)
    chunked = profile_csv(path)
    whole = profile_csv(pd.read_csv(path), path=str(path))
    assert chunked == whole
    col_b = next(c for c in chunked["columns"] if c["name"] == "b")
    assert col_b["top_values"] == [("1.0", 1)]


def test_uniformly_ragged_rows_are_rejected_not_shifted(tmp_path):
    # every row one field wider than the header: pandas used to promote
    # the first field to the index instead of raising, so the profile
    # showed shifted columns and clean dropped the first field entirely
    for text in ("name,age\nAlice,30,extra1\nBob,25,extra2\n",
                 "name;age\nAlice;30;extra1\nBob;25;extra2\n",
                 "name|age\nAlice|30|extra1\nBob|25|extra2\n"):
        path = tmp_path / "ragged.csv"
        path.write_text(text)
        with pytest.raises(pd.errors.ParserError):
            load_csv(path)
        with pytest.raises(pd.errors.ParserError):
            profile_csv(path)  # the chunked path too
