"""The detector consumes only one intact, version-pinned original."""

import pytest

from src import session_source


@pytest.mark.asyncio
async def test_ranges_are_reassembled_and_checked(tmp_path, monkeypatch):
    payload = b"abcdefghijklmnopqrstuvwxyz"
    job = {"source_url": "https://b2.example/recording", "etag": "test-version", "size_bytes": len(payload)}
    calls = []

    async def curl(url, etag, path, size, span):
        assert etag == job["etag"]
        assert size == len(payload)
        calls.append(span)
        start, end = span
        path.write_bytes(payload[start:end + 1])
        return "206", f"bytes {start}-{end}/{size}"

    monkeypatch.setattr(session_source, "RANGE_BYTES", 5)
    monkeypatch.setattr(session_source, "RANGED_MIN_BYTES", 10)
    monkeypatch.setattr(session_source, "_curl", curl)
    path = await session_source.download_session_source(job, tmp_path)
    assert path.read_bytes() == payload
    assert calls == [(0, 4), (5, 9), (10, 14), (15, 19), (20, 24), (25, 25)]
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.asyncio
async def test_bad_content_range_falls_back_to_pinned_single_get(tmp_path, monkeypatch):
    payload = b"abcdefghij"
    job = {"source_url": "https://b2.example/recording", "etag": "immutable", "size_bytes": len(payload)}
    calls = []

    async def curl(url, etag, path, size, span):
        assert etag == "immutable"
        calls.append(span)
        if span:
            path.write_bytes(b"0123456789")
            return "206", "bytes 5-14/10"
        path.write_bytes(payload)
        return "200", ""

    monkeypatch.setattr(session_source, "RANGED_MIN_BYTES", 5)
    monkeypatch.setattr(session_source, "_curl", curl)
    path = await session_source.download_session_source(job, tmp_path)
    assert path.read_bytes() == payload
    assert calls == [(0, 9), None]
    assert list(tmp_path.iterdir()) == [path]
