"""Smoke tests for app.py — Flask test client, no server needed."""

import io
import os
import re

import pytest

from app import app

SAMPLE_PATH = os.path.join(os.path.dirname(__file__), "..", "samples", "messy.csv")


@pytest.fixture
def client():
    app.config["TESTING"] = True
    return app.test_client()


def _sample_bytes():
    with open(SAMPLE_PATH, "rb") as f:
        return f.read()


def _profile_sample(client):
    """Upload the sample CSV and return (response, file_id)."""
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(_sample_bytes()), "messy.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    match = re.search(r"/clean/([0-9a-f]+)", resp.get_data(as_text=True))
    assert match, "results page should link the clean form"
    return resp, match.group(1)


def test_index_returns_200(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert b"csv-doctor" in resp.data
    assert b"Try the sample file" in resp.data


def test_profile_upload_shows_real_numbers(client):
    resp, _ = _profile_sample(client)
    # 10 rows, 4 columns, 1 duplicate row — straight from the sample file
    assert b'<span class="stat-value">10</span>' in resp.data
    assert b"Duplicate rows" in resp.data
    assert b"Name" in resp.data
    assert b"Age" in resp.data
    assert b"999" in resp.data  # the score outlier shows up in the preview


def test_profile_sample_button(client):
    resp = client.post("/profile", data={"use_sample": "1"})
    assert resp.status_code == 200
    assert b"messy.csv" in resp.data
    assert b"Duplicate rows" in resp.data


def test_profile_pasted_text(client):
    resp = client.post("/profile", data={"pasted": "a,b\n1,2\n3,4\n"})
    assert resp.status_code == 200
    assert b"Rows" in resp.data


def test_profile_oversize_upload_returns_friendly_413(client):
    big = b"a,b\n" + b"1,2\n" * (11 * 1024 * 1024 // 4)  # ~11 MB of rows
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(big), "big.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 413
    assert b"10 MB" in resp.data
    # the app's own page, not Flask's bare "Request Entity Too Large"
    assert b"csv-doctor" in resp.data


def test_profile_empty_file_returns_400(client):
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(b""), "empty.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert b"empty" in resp.data.lower()


def test_profile_garbage_returns_400(client):
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(b"\xff\xfe\x00\x01not a csv"), "bad.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert b"error" in resp.data.lower() or b"not valid" in resp.data.lower()


def test_profile_non_csv_extension_returns_400(client):
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(b"a,b\n1,2\n"), "data.txt")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 400
    assert b"not a CSV" in resp.data


def test_clean_flow_and_downloads(client):
    _, file_id = _profile_sample(client)
    resp = client.post(
        f"/clean/{file_id}",
        data={"strip": "on", "lower": "on", "dedupe": "on"},
    )
    assert resp.status_code == 200
    assert b"Cleaned result" in resp.data
    # 10 rows in, 9 out: strip makes the two Alice rows identical, dedupe drops one
    assert b"10 rows" in resp.data
    assert b"9 rows" in resp.data
    assert b"<th>name</th>" in resp.data  # headers lowercased
    assert b"<td>Alice</td>" in resp.data  # stray spaces stripped

    resp = client.get(f"/download/{file_id}")
    assert resp.status_code == 200
    assert resp.mimetype == "text/csv"
    assert b"name,age,city,score" in resp.data
    assert b"Alice,30.0,Irvine,88.5" in resp.data  # age stays float — it had missing values

    resp = client.get(f"/report/{file_id}")
    assert resp.status_code == 200
    assert b"csv-doctor profile" in resp.data


def test_download_before_clean_returns_404(client):
    _, file_id = _profile_sample(client)
    assert client.get(f"/download/{file_id}").status_code == 404
    assert client.get(f"/report/{file_id}").status_code == 404


def test_clean_unknown_file_returns_404(client):
    resp = client.post("/clean/nope", data={})
    assert resp.status_code == 404


def test_unknown_file_id_shows_friendly_404(client):
    # a stale file_id (server restarted, upload evicted) used to get
    # Flask's bare 404 page — now it lands back on the upload page
    resp = client.post("/clean/nope", data={})
    assert resp.status_code == 404
    assert b"upload the CSV again" in resp.data
    resp = client.get("/download/nope")
    assert resp.status_code == 404
    assert b"upload the CSV again" in resp.data
    resp = client.get("/report/nope")
    assert resp.status_code == 404
    assert b"upload the CSV again" in resp.data
    resp = client.get("/nope")
    assert resp.status_code == 404
    assert b"upload the CSV again" in resp.data


def test_profile_semicolon_upload_shows_two_columns(client):
    resp = client.post(
        "/profile",
        data={"csv": (io.BytesIO(b"name;age\nAlice;30\nBob;25\n"), "semi.csv")},
        content_type="multipart/form-data",
    )
    assert resp.status_code == 200
    html = resp.get_data(as_text=True)
    assert "2 columns" in " ".join(html.split())
    assert "<th>name</th>" in html and "<th>age</th>" in html


def test_semicolon_upload_keeps_commas_in_addresses(client):
    data = b"name;address\nAlice;Irvine\nBob;Paris, France\n"
    resp = client.post("/profile", data={"csv": (io.BytesIO(data), "addresses.csv")})
    assert resp.status_code == 200
    assert b"<td>Paris, France</td>" in resp.data


def test_report_download_filename_is_quoted(client):
    # the report route built Content-Disposition by hand, so an upload
    # named "report;final.csv" produced filename=report;final_... —
    # the semicolon ends the filename parameter and the browser saves
    # it as just "report". Non-ASCII names went out as raw UTF-8 in
    # the header, which a real WSGI server can't even encode.
    for upload_name, expected in [
        ("report;final.csv", 'filename="report;final_clean_profile.md"'),
        ("my data.csv", 'filename="my data_clean_profile.md"'),
        ("数据.csv", "filename*=UTF-8''%E6%95%B0%E6%8D%AE_clean_profile.md"),
    ]:
        resp = client.post(
            "/profile",
            data={"csv": (io.BytesIO(b"a,b\n1,2\n"), upload_name)},
            content_type="multipart/form-data",
        )
        assert resp.status_code == 200
        match = re.search(r"/clean/([0-9a-f]+)", resp.get_data(as_text=True))
        file_id = match.group(1)
        assert client.post(f"/clean/{file_id}", data={"strip": "on"}).status_code == 200
        resp = client.get(f"/report/{file_id}")
        assert resp.status_code == 200
        assert expected in resp.headers["Content-Disposition"]
