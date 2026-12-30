"""Cleaning operations for csv-doctor.

Each op is a small function on a DataFrame. clean() chains the requested ones
in a fixed order: strip -> lower -> smart_fill -> dropna -> fillna -> dedupe.
"""

import math

import pandas as pd


def clean(df, ops):
    """Apply cleaning ops to *df* and return a new DataFrame.

    *ops* is a dict, e.g.
        {"strip": True, "lower": True, "dropna": True, "fillna": "0", "dedupe": True}
    Missing keys are treated as off. fillna=None means don't fill.
    """
    df = df.copy()

    if ops.get("strip"):
        df = strip_whitespace(df)
    if ops.get("lower"):
        df = lowercase_columns(df)
    # smart_fill runs before dropna so filled rows survive it. fillna stays
    # after dropna for backward compatibility — it only fills rows that
    # dropna would have removed anyway, i.e. it has an effect when dropna
    # was skipped or couldn't fill a column (e.g. all-missing).
    if ops.get("smart_fill"):
        df = smart_fill(df)
    if ops.get("dropna"):
        df = df.dropna()
    if ops.get("fillna") is not None:
        df = df.fillna(_coerce(ops["fillna"]))
    if ops.get("dedupe"):
        df = df.drop_duplicates()

    return df


def strip_whitespace(df):
    """Strip leading/trailing whitespace from text values in place-ish."""
    # is_string_dtype covers both the old object dtype and the str dtype
    # pandas 3 reads text columns into — checking the dtype string
    # ("object" / "string") misses the latter.
    for col in df.columns:
        if pd.api.types.is_string_dtype(df[col].dtype):
            df[col] = df[col].map(lambda v: v.strip() if isinstance(v, str) else v)
    return df


def lowercase_columns(df):
    """Lowercase column names (and trim stray spaces while at it).

    Headers that collide after lowering ("Name" vs "name") get a numeric
    suffix so every column stays addressable — pandas allows duplicate
    labels, but they make df["name"] ambiguous.
    """
    used = set()
    renamed = []
    for c in df.columns:
        name = str(c).strip().lower()
        base, n = name, 0
        # Bump the suffix until the name is free — a suffixed name can
        # itself collide with a real header (e.g. "Name,name_1,NAME").
        while name in used:
            n += 1
            name = f"{base}_{n}"
        used.add(name)
        renamed.append(name)
    df.columns = renamed
    return df


def smart_fill(df):
    """Fill missing values from each column's own data.

    Numeric columns get their median; everything else gets its most common
    value. Columns that are entirely missing are left alone — there's no
    sensible value to fill them with.
    """
    df = df.copy()
    for col in df.columns:
        s = df[col]
        if s.isna().all():
            continue  # nothing to fill from — leave it missing
        if pd.api.types.is_numeric_dtype(s.dtype) and not pd.api.types.is_bool_dtype(
            s.dtype
        ):
            fill = s.median()
        else:
            modes = s.mode(dropna=True)
            fill = modes.iloc[0] if not modes.empty else None
        if pd.isna(fill):
            continue
        df[col] = s.fillna(fill)
    return df


def _coerce(value):
    """Turn a CLI string into int/float when it looks like one, else keep it."""
    # int()/float() also accept underscores ("1_0" -> 10) and non-ASCII
    # digits ("١٢" -> 12), so a typo'd or pasted --fillna value silently
    # filled a different number than the one typed. Only a plain ASCII
    # numeric string counts as a number here; the rest stays literal
    # text, like "nan"/"inf" below.
    if isinstance(value, str) and ("_" in value or not value.isascii()):
        return value
    for cast in (int, float):
        try:
            result = cast(value)
        except (ValueError, TypeError):
            continue
        # float("nan") parses, but filling with NaN fills nothing —
        # keep the literal string so --fillna nan writes "nan". Same
        # for inf/-inf: filling missing values with infinity is never
        # the intent, so --fillna inf writes the text "inf" instead.
        if isinstance(result, float) and not math.isfinite(result):
            return value
        return result
    return value
