"""Profiling logic for csv-doctor.

load_csv() reads a CSV (comma, semicolon, tab, or pipe separated). profile_csv()
returns a plain-dict summary: shape, duplicates, and per-column stats. Dicts on purpose — easy to dump to JSON later or hand to
the report renderer without dragging pandas along.
"""

import os
import warnings
from collections import Counter

import numpy as np
import pandas as pd

# Columns with at most this many distinct values get a "top values" breakdown.
LOW_CARDINALITY_CUTOFF = 12

# Rows per chunk when profiling a file path — the whole file is never in
# memory at once, only one chunk plus the per-column counters.
CHUNK_ROWS = 100_000

_BOOL_WORDS = {"true", "false", "t", "f", "yes", "no", "y", "n", "1", "0"}

# Stands in for NaN in row tuples when counting duplicates — NaN != NaN,
# so two identical rows with a missing value would otherwise never match.
_NAN = object()


def load_csv(source):
    """Read a CSV path or file-like object into a DataFrame.

    Read as comma-separated first. Only if that gives one column whose name
    contains ';' or a tab, re-read with delimiter sniffing — sniffing a
    genuinely single-column file directly mis-splits it. A '|' header (with
    no ';' or tab) re-reads with an explicit '|', since the sniffer garbles
    quoted fields that contain a pipe.
    """
    df = pd.read_csv(source)
    if len(df.columns) == 1:
        sep = _sep_for_header(df.columns[0])
        if sep != ",":
            if hasattr(source, "seek"):
                source.seek(0)
            if sep is None:
                df = pd.read_csv(source, sep=None, engine="python")
            else:
                df = pd.read_csv(source, sep=sep)
    return _reject_shifted(df)


def _reject_shifted(df):
    # Every row one field wider than the header: pandas doesn't raise,
    # it silently makes the first field the index and shifts every
    # column, so cleaning would drop that field for good. Without
    # index_col a non-RangeIndex only comes from that shift. Raise the
    # same ParserError a mixed ragged file gets, so callers' existing
    # "couldn't parse" handling covers it.
    if not isinstance(df.index, pd.RangeIndex):
        raise pd.errors.ParserError("rows have more fields than the header")
    return df


def profile_csv(source, top_n=5, path=None):
    """Profile the CSV at *source* and return a summary dict.

    *source* is a file path, or an already-loaded DataFrame — pass the
    frame when you have one, to avoid reading the same file twice
    (e.g. profiling the cleaned frame right after `clean`).
    *path* overrides the reported source, handy when a DataFrame came
    from a known file.
    """
    if isinstance(source, pd.DataFrame):
        df = source
    elif _is_path(source):
        # a file path streams in chunks; file-like objects still go
        # through load_csv() (can't rewind a chunk reader reliably)
        return _profile_csv_chunked(source, top_n, path)
    else:
        df = load_csv(source)
        if path is None:
            path = str(source)
    return {
        "path": path,
        "n_rows": len(df),
        "n_columns": len(df.columns),
        "duplicate_rows": int(df.duplicated().sum()),
        "columns": [_profile_column(df[col], top_n) for col in df.columns],
    }


def _is_path(source):
    return isinstance(source, (str, os.PathLike))


def _sniff_sep(path):
    """Delimiter for a path, using the same rule as load_csv()."""
    head = pd.read_csv(path, nrows=0)
    if len(head.columns) == 1:
        return _sep_for_header(head.columns[0])
    return ","


def _sep_for_header(name):
    """Delimiter implied by a lone comma-read header; None means sniff."""
    name = str(name)
    if any(d in name for d in ";\t"):
        return None  # let the python engine sniff it
    if "|" in name:
        return "|"
    return ","


def _is_nan(value):
    return isinstance(value, float) and value != value


def _canon(value):
    """One key per logical value, whichever dtype a chunk inferred.

    pandas infers dtypes per chunk: a column that is all numbers for
    the first 100k rows reads as int64 there (30), but a later chunk
    holding one text value reads as object ("30"). Used raw as
    Counter/row keys, 30 and "30" never merge — split counts, an
    inflated unique count, missed duplicates. Canonicalize at
    accumulation time so chunked matches the in-memory profile.

    Strings only convert when they round-trip ("30" -> 30, but
    "030", "+30" and " 30" stay strings, as a whole-file object
    column keeps them). Known residual: a mixed column holding both
    "30" and "30.0" as text merges them numerically here, where a
    whole-file object column would keep both strings.
    """
    if isinstance(value, (bool, np.bool_)):
        return "True" if value else "False"
    if isinstance(value, (int, np.integer)):
        return int(value)
    if isinstance(value, (float, np.floating)):
        return float(value)
    if isinstance(value, str):
        try:
            as_int = int(value)
        except ValueError:
            as_int = None
        if as_int is not None and str(as_int) == value:
            return as_int
        try:
            as_float = float(value)
        except ValueError:
            return value
        return as_float if repr(as_float) == value else value
    return value


def _profile_csv_chunked(source, top_n, path):
    """Profile a file path in chunks instead of loading it whole.

    Accumulates per-column value counts, null counts, and one hash per
    distinct row, then derives each column's stats straight from those
    counters — the counters are the only thing held, a full column is
    never rebuilt, so peak memory is one chunk plus the counters, not
    the whole file. The trade-off is the counters: a column where
    nearly every value is different (like an ID column) still keeps
    one entry per distinct value.
    """
    sep = _sniff_sep(source)
    kwargs = {"chunksize": CHUNK_ROWS}
    if sep is None:
        kwargs.update({"sep": None, "engine": "python"})
    elif sep != ",":
        kwargs["sep"] = sep

    columns = None
    counts, nulls = {}, {}
    n_rows = 0
    seen_rows, duplicates = set(), 0

    for chunk in pd.read_csv(source, **kwargs):
        _reject_shifted(chunk)
        if columns is None:
            columns = list(chunk.columns)
            for col in columns:
                counts[col] = Counter()
                nulls[col] = 0
        n_rows += len(chunk)
        for row in chunk.itertuples(index=False, name=None):
            key = tuple(_NAN if _is_nan(v) else _canon(v) for v in row)
            if key in seen_rows:
                duplicates += 1
            else:
                seen_rows.add(key)
            for col, value in zip(columns, row):
                if _is_nan(value):
                    nulls[col] += 1
                else:
                    counts[col][_canon(value)] += 1

    if columns is None or n_rows == 0:
        # header-only file: no rows to accumulate from — profile the
        # (tiny) frame through the normal path so it matches exactly
        df = load_csv(source)
        if path is None:
            path = str(source)
        return {
            "path": path,
            "n_rows": len(df),
            "n_columns": len(df.columns),
            "duplicate_rows": int(df.duplicated().sum()),
            "columns": [_profile_column(df[col], top_n) for col in df.columns],
        }

    profiled = [
        _profile_column_from_counts(counts[col], nulls[col], n_rows, top_n, col)
        for col in columns
    ]

    return {
        "path": path if path is not None else str(source),
        "n_rows": n_rows,
        "n_columns": len(columns),
        "duplicate_rows": duplicates,
        "columns": profiled,
    }


def _profile_column(series, top_n):
    # an empty column has no mean — isna().mean() is NaN, which used to
    # surface in the report as "Null: nan%" for a header-only file
    null_pct = 0.0 if len(series) == 0 else round(float(series.isna().mean()) * 100, 2)
    return {
        "name": series.name,
        "inferred_type": infer_type(series),
        "null_pct": null_pct,
        "n_unique": int(series.nunique(dropna=True)),
        "top_values": _top_values(series, top_n),
        "outliers": _outlier_summary(series),
    }


def _profile_column_from_counts(counts, null_count, n_rows, top_n, name):
    """Same dict as _profile_column(), derived from a value Counter.

    The chunked path accumulates counts instead of holding the column,
    so every stat has to come from those counts: type from the distinct
    values only, top values from Counter.most_common (ties in first-seen
    order, same as value_counts), outliers from a weighted quantile.
    """
    n_unique = len(counts)
    # pandas normalizes mixed int/float keys when building a Series: a
    # chunk with no NaN reads age as int64 (25), the full file as
    # float64 (25.0). The old rebuild got that coercion for free, and
    # the in-memory path gets it from its own Series — apply it here to
    # the distinct values only (cheap: n_unique entries, not n_rows).
    # Type checks only need the distinct values, never the full column.
    distinct = pd.Series(list(counts.keys()), name=name)
    normed = Counter()
    for key, value in zip(counts.keys(), distinct.tolist()):
        normed[value] += counts[key]
    counts = normed
    if null_count and counts and all(type(k) is int for k in counts):
        # pandas reads an integer column with any missing value as
        # float64 whole-file, but a chunk holding only non-null rows
        # reads as int64 — and the NaN-only chunks contribute no keys
        # for the Series above to coerce against. Promote the int keys
        # so top values render "1.0", matching the in-memory profile.
        counts = Counter({float(k): v for k, v in counts.items()})
    inferred = infer_type(distinct)
    top = None
    if n_unique <= LOW_CARDINALITY_CUTOFF:
        top = [(str(v), int(c)) for v, c in counts.most_common(top_n)]
    return {
        "name": name,
        "inferred_type": inferred,
        "null_pct": round(null_count / n_rows * 100, 2),
        "n_unique": n_unique,
        "top_values": top,
        "outliers": (
            _outlier_summary_from_counts(counts)
            if inferred in ("int", "float")
            else None
        ),
    }


def _weighted_quantile(pairs, q):
    """Quantile of a weighted multiset, pandas-linear style.

    pairs is a sorted [(value, count), ...]. Position is q * (N - 1),
    interpolated linearly between the bracketing values — the same
    rule pandas' Series.quantile uses by default.
    """
    total = sum(c for _, c in pairs)
    pos = q * (total - 1)
    lo = int(pos)
    frac = pos - lo

    def _value_at(i):
        seen = 0
        for value, count in pairs:
            seen += count
            if i < seen:
                return value
        return pairs[-1][0]  # unreachable while i < total

    v_lo = _value_at(lo)
    if frac == 0 or lo + 1 >= total:
        return float(v_lo)
    return float(v_lo) + frac * (float(_value_at(lo + 1)) - float(v_lo))


def _outlier_summary_from_counts(counts):
    """IQR outlier count from a value Counter; same rule as _outlier_summary()."""
    # values that parse as numbers sort numerically — a string column
    # that inferred as int/float only ever holds numeric strings
    pairs = sorted(counts.items(), key=lambda kv: float(kv[0]))
    n = sum(c for _, c in pairs)
    if n < 4:
        return {"count": 0, "pct": 0.0, "bounds": None}  # not enough data for IQR

    q1, q3 = _weighted_quantile(pairs, 0.25), _weighted_quantile(pairs, 0.75)
    iqr = q3 - q1
    if iqr == 0:
        return {"count": 0, "pct": 0.0, "bounds": None}

    lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    flagged = sum(c for v, c in pairs if float(v) < lower or float(v) > upper)
    return {
        "count": int(flagged),
        "pct": round(float(flagged) / n * 100, 2),
        "bounds": (round(float(lower), 4), round(float(upper), 4)),
    }


def infer_type(series):
    """Best-effort type guess from the non-null values.

    Returns one of: bool, int, float, date, string, empty.
    """
    s = series.dropna()
    if s.empty:
        return "empty"

    # pandas reads int columns with missing values as float64 ("30" -> 30.0),
    # so check numeric dtypes before falling back to string parsing.
    if pd.api.types.is_bool_dtype(s.dtype):
        return "bool"
    if pd.api.types.is_integer_dtype(s.dtype):
        return "int"
    if pd.api.types.is_float_dtype(s.dtype):
        return "int" if (s % 1 == 0).all() else "float"
    if pd.api.types.is_datetime64_any_dtype(s.dtype):
        return "date"

    as_str = s.astype(str).str.strip()

    if as_str.str.lower().isin(_BOOL_WORDS).all():
        return "bool"

    # int before float — "30" is an int, "30.5" isn't.
    try:
        as_str.astype("int64")
        return "int"
    except (ValueError, TypeError):
        pass

    try:
        as_str.astype("float64")
        return "float"
    except (ValueError, TypeError):
        pass

    # dateutil's format-guessing is chatty; keep it quiet during the probe.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        try:
            pd.to_datetime(as_str, errors="raise")
            return "date"
        except (ValueError, TypeError):
            pass

    return "string"


def _top_values(series, n):
    """Most common values, but only for low-cardinality columns."""
    if series.nunique(dropna=True) > LOW_CARDINALITY_CUTOFF:
        return None
    counts = series.value_counts(dropna=True).head(n)
    return [(str(value), int(count)) for value, count in counts.items()]


def _outlier_summary(series):
    """IQR outlier count for numeric columns; None for everything else."""
    if infer_type(series) not in ("int", "float"):
        return None

    s = pd.to_numeric(series, errors="coerce").dropna()
    if len(s) < 4:
        return {"count": 0, "pct": 0.0, "bounds": None}  # not enough data for IQR

    q1, q3 = s.quantile(0.25), s.quantile(0.75)
    iqr = q3 - q1
    if iqr == 0:
        return {"count": 0, "pct": 0.0, "bounds": None}

    lower, upper = q1 - 1.5 * iqr, q3 + 1.5 * iqr
    flagged = ((s < lower) | (s > upper)).sum()
    return {
        "count": int(flagged),
        "pct": round(float(flagged) / len(s) * 100, 2),
        "bounds": (round(float(lower), 4), round(float(upper), 4)),
    }
