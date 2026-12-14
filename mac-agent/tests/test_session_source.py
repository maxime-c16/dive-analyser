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


@pytest.mark.asyncio
async def test_preview_source_is_bounded_and_version_pinned(tmp_path, monkeypatch):
    import asyncio

    cache = session_source.PreviewSource()
    work = tmp_path / "session-detect"
    work.mkdir()
    source = work / "session.mov"
    source.write_bytes(b"movie")
    url = "https://store.example/bucket/video.mov"
    job = {"source_url": url + "?sig=first", "etag": "v1", "size_bytes": 5}
    preview = {"source_url": url + "?sig=second", "source_etag": "v1"}
    cache.retain(job, source, reserve=10**20)
    assert source.exists() and cache.lookup(preview) is None
    cache.retain(job, source, reserve=0)
    local = cache.lookup(preview)
    assert not source.exists() and local.read_bytes() == b"movie"
    for mismatch in [
        {"source_etag": None}, {"source_etag": "v2"}, {"source_url": url + ".other"},
        {"source_url": url.replace("store.", "other.")},
    ]:
        assert cache.lookup({**preview, **mismatch}) is None
    local.write_bytes(b"shorter than expected")
    assert cache.lookup(preview) is None and not local.exists()
    source.write_bytes(b"movie")
    monkeypatch.setattr(session_source, "PREVIEW_SOURCE_TTL_S", 0)
    cache.retain(job, source, reserve=0)
    path = cache.lookup(preview)
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not path.exists()
    assert cache.lookup(preview) is None
