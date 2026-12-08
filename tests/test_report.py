import pandas as pd

from profiler import profile_csv
from report import render_report


def test_top_values_escape_pipes_and_newlines():
    df = pd.DataFrame({"choice": ["a|b", "a|b", "plain", "x\ny"]})
    report = render_report(profile_csv(df, path="t.csv"))
    assert r"| a\|b | 2 |" in report
    assert "| x y | 1 |" in report
