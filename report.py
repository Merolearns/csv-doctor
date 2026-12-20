"""Render a profile dict (from profiler.profile_csv) as Markdown."""


def render_report(profile):
    # The source sits inside a code span and column names become
    # headings — a backtick in the filename would close the span, and
    # a newline in either would inject a new heading into the report.
    source = (profile["path"] or "data").replace("`", "'")
    source = source.replace("\r", " ").replace("\n", " ")
    lines = [
        f"# csv-doctor profile: `{source}`",
        "",
        "## Overview",
        "",
        f"- Rows: {profile['n_rows']:,}",
        f"- Columns: {profile['n_columns']}",
        f"- Duplicate rows: {profile['duplicate_rows']:,}",
        "",
        "## Columns",
        "",
    ]

    for col in profile["columns"]:
        col_name = col["name"].replace("\r", " ").replace("\n", " ")
        lines.append(f"### {col_name}")
        lines.append("")
        lines.append(f"- Inferred type: `{col['inferred_type']}`")
        lines.append(f"- Null: {col['null_pct']}%")
        lines.append(f"- Unique values: {col['n_unique']}")

        if col["top_values"]:
            lines.append("- Top values:")
            lines.append("")
            lines.append("| value | count |")
            lines.append("|---|---|")
            for value, count in col["top_values"]:
                # A pipe or newline in the value would break the table row.
                safe = value.replace("|", "\\|").replace("\r", " ").replace("\n", " ")
                lines.append(f"| {safe} | {count} |")
            lines.append("")

        outliers = col["outliers"]
        if outliers and outliers["count"]:
            lo, hi = outliers["bounds"]
            lines.append(
                f"- Outliers (IQR): {outliers['count']} "
                f"({outliers['pct']}%), outside [{lo}, {hi}]"
            )

        lines.append("")

    return "\n".join(lines).rstrip() + "\n"
