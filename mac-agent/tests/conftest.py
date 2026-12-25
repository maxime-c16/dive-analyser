"""Pytest fixtures for mac-agent tests."""

import pytest
import asyncio

# Portable tests must never open a real Photos library. Where the real
# adapter is importable (macOS with osxphotos installed) native usage stays
# available — unless DIVE_AGENT_PORTABLE_TESTS=1 forces the portable suite's
# read-refusing Photos boundary (docs/PHOTOS_CLEANUP_PERMISSIONS.md). On those
# boxes the boundary only exists when the native dep is absent, so the tier
# stays runnable on Linux runners and macOS dev machines without osxphotos
# instead of dying at collection with ModuleNotFoundError.
import sys
import os
from types import ModuleType

try:
    __import__("osxphotos")
    _osxphotos_native = True
except ModuleNotFoundError:
    _osxphotos_native = False

if not _osxphotos_native or os.environ.get("DIVE_AGENT_PORTABLE_TESTS") == "1":
    photos_boundary = ModuleType("osxphotos")

    def native_photos_unavailable(*args, **kwargs):
        raise RuntimeError("real Photos access requires macOS osxphotos; use a test reader")

    photos_boundary.PhotosDB = native_photos_unavailable
    sys.modules["osxphotos"] = photos_boundary

from src.config import ServerConfig, SyncConfig
from src.sync_client import SyncClient


@pytest.fixture
def event_loop():
    """Create event loop for async tests."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()


@pytest.fixture
def server_config():
    """Server configuration for testing."""
    return ServerConfig(
        url="http://localhost:8000",
        api_key="test_api_key_1234567890",
        timeout_seconds=30,
    )


@pytest.fixture
def sync_config():
    """Sync configuration for testing."""
    return SyncConfig(
        interval_seconds=300,
        batch_size=50,
        max_retries=3,
    )


@pytest.fixture
async def sync_client(server_config, sync_config):
    """Create sync client for testing."""
    from src.error_recovery import RetryConfig

    retry_config = RetryConfig(
        max_retries=sync_config.max_retries,
        initial_delay=0.1,  # Fast backoff for tests
        max_delay=1.0,
    )
    client = SyncClient(server_config, retry_config)
    yield client
    await client.close()
