"""Network connectivity detection and monitoring.

Uses curl subprocess for connectivity checks because macOS Sequoia blocks
direct Python socket access from LaunchAgent daemons.
"""

import asyncio
import logging
import subprocess
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


async def is_online(server_url: str, timeout: float = 5.0, ca_cert_path: str = "") -> bool:
    """
    Check if network is online and server is reachable via curl.

    Args:
        server_url: Server URL to check connectivity
        timeout: Timeout in seconds for the check
        ca_cert_path: Optional internal CA bundle for TLS verification;
            provided so the probe matches the real client behavior (the
            production backend uses an internal CA). Without it a probe
            against the HTTPS endpoint fails at TLS handshake and the
            daemon would never consider itself online.

    Returns:
        True if online and reachable, False otherwise
    """
    try:
        cmd = ["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}",
               "--max-time", str(int(timeout))]
        if ca_cert_path:
            cmd.extend(["--cacert", ca_cert_path])
        cmd.append(server_url)
        result = await asyncio.to_thread(
            subprocess.run,
            cmd,
            capture_output=True, text=True, timeout=timeout + 5,
        )
        status = result.stdout.strip()
        if status and status != "000":
            logger.debug(f"Server reachable: HTTP {status}")
            return True
        # P4.3: surface the mechanical failure reason (exit code + stderr tail)
        # at WARNING so intermittent probe 000s are diagnosable from the log
        # instead of only being visible at DEBUG level. TLS verification is
        # never weakened: the CA bundle stays authoritative.
        stderr_tail = (result.stderr or "").strip()[-300:]
        logger.warning(
            "Connectivity probe returned %s (curl exit %s) for %s%s",
            status,
            result.returncode,
            server_url,
            f": {stderr_tail}" if stderr_tail else "",
        )
        return False
    except Exception as e:
        logger.warning(f"Connectivity probe failed: {e}")
        return False


async def wait_for_network(
    server_url: str,
    timeout: float = 300.0,
    check_interval: float = 5.0,
    ca_cert_path: str = "",
) -> bool:
    """
    Wait for network to become available.

    Checks connectivity every check_interval seconds with exponential backoff.

    Args:
        server_url: Server URL to check
        timeout: Maximum time to wait in seconds (default: 5 minutes)
        check_interval: Initial interval between checks in seconds (grows exponentially)
        ca_cert_path: Optional internal CA bundle passed through to the probe

    Returns:
        True if network becomes available, False if timeout exceeded
    """
    start_time = datetime.now()
    deadline = start_time + timedelta(seconds=timeout)
    current_interval = check_interval
    max_interval = 60.0  # Cap backoff at 60 seconds

    while datetime.now() < deadline:
        logger.info("Checking if network is available...")

        if await is_online(server_url, timeout=min(5.0, current_interval), ca_cert_path=ca_cert_path):
            elapsed = (datetime.now() - start_time).total_seconds()
            logger.info(f"Network is back online (waited {elapsed:.1f}s)")
            return True

        # Calculate time remaining
        time_remaining = (deadline - datetime.now()).total_seconds()
        if time_remaining <= 0:
            logger.error(f"Network timeout after {timeout:.1f}s")
            return False

        # Wait before next check with exponential backoff
        wait_time = min(current_interval, time_remaining)
        logger.info(
            f"Network offline. Retrying in {wait_time:.1f}s "
            f"({time_remaining:.0f}s remaining)"
        )

        try:
            await asyncio.sleep(wait_time)
            # Exponential backoff: 5s, 10s, 20s, 40s, 60s, 60s, ...
            current_interval = min(current_interval * 2, max_interval)
        except asyncio.CancelledError:
            logger.info("Network wait cancelled")
            return False

    logger.error(f"Network timeout exceeded ({timeout:.1f}s)")
    return False
