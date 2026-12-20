import pandas as pd

from profiler import profile_csv
from report import render_report


def test_top_values_escape_pipes_and_newlines():
    df = pd.DataFrame({"choice": ["a|b", "a|b", "plain", "x\ny"]})
    report = render_report(profile_csv(df, path="t.csv"))
    assert r"| a\|b | 2 |" in report
    assert "| x y | 1 |" in report


def test_headings_escape_newlines_and_backticks():
    # a column name or filename carrying a newline used to inject a
    # fresh Markdown heading into the report, and a backtick in the
    # filename closed the code span around it
    df = pd.DataFrame({"a\n## injected": [1, 2]})
    report = render_report(profile_csv(df, path="x`y\n# evil.csv"))
    assert "# csv-doctor profile: `x'y # evil.csv`" in report
    assert "### a ## injected" in report
    assert "\n## injected" not in report
    assert "\n# evil" not in report
