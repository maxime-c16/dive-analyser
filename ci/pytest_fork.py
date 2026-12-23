"""Run one pytest session's tests in forked workers (loaded with ``-p ci.pytest_fork``).

    DIVE_CI_WORKERS=4 python -m pytest ... -p ci.pytest_fork

Importing the application and collecting takes longer than many whole test
files. pytest-xdist repeats both in every worker; here the session does them
once, then forks. Workers take the next test from a shared counter, and the
parent replays their reports, so JUnit, the terminal, the exit code and
ci/pytest_results.py work as in a serial run.

Each worker is a separate process: in-memory databases, module state and
environment changes never cross workers. PostgreSQL is the one shared service,
so a worker's connections to the disposable ``calendar_test_*`` database go to
its own copy, ``<name>_w<n>``.

Which tests share a worker varies from run to run, so a test must pass whatever
ran before it. DIVE_CI_FRESH=1 gives every test a process of its own, slower,
to find those that only pass after another one.

A worker that dies fails the test it was running, and its remaining tests go to
the others. If no worker is left, the missing outcomes fail check-results.py.
"""
import json
import multiprocessing
import os
from pathlib import Path
import pickle
import selectors
import struct
import sys
import tempfile
import time
import traceback

import pytest
from _pytest.capture import FDCapture

# How a DIVE_CI_FRESH process says its test ran to the end: not 0, which a test
# calling os._exit(0) would also give.
FINISHED = 87
POSTGRES_URL = "CALENDAR_TEST_DATABASE_URL"


def _workers() -> int:
    return int(os.environ.get("DIVE_CI_WORKERS") or 1)


def _wait_for_postgres() -> None:
    """ci/postgres.sh starts its server and this session together: importing
    the tests takes as long as pulling the image."""
    seconds = float(os.environ.get("DIVE_CI_POSTGRES_WAIT") or 0)
    if not seconds:
        return
    import psycopg2
    from sqlalchemy.engine import make_url

    url = make_url(os.environ[POSTGRES_URL]).set(drivername="postgresql").render_as_string(hide_password=False)
    deadline = time.monotonic() + seconds
    while True:
        try:
            psycopg2.connect(url, connect_timeout=5).close()
            return
        except psycopg2.OperationalError as error:
            if time.monotonic() > deadline:
                raise pytest.UsageError(f"PostgreSQL did not start: {error}")
            time.sleep(0.1)


def _own_postgres_database(number: int) -> None:
    given = os.environ.get(POSTGRES_URL)
    if not given:
        return
    import psycopg2
    from psycopg2.extensions import make_dsn, parse_dsn
    from sqlalchemy.engine import make_url

    shared = make_url(given).database or ""
    assert shared.startswith("calendar_test_"), "Disposable calendar_test_* PostgreSQL database required"
    own = f"{shared}_w{number}"
    connect = psycopg2.connect
    admin = connect(make_url(given).set(drivername="postgresql").render_as_string(hide_password=False))
    try:
        admin.autocommit = True
        with admin.cursor() as cursor:
            cursor.execute(f'DROP DATABASE IF EXISTS "{own}" WITH (FORCE)')
            cursor.execute(f'CREATE DATABASE "{own}"')
    finally:
        admin.close()

    def connect_to_own(dsn=None, connection_factory=None, cursor_factory=None, **kwargs):
        options = parse_dsn(make_dsn(dsn, **kwargs))
        if options.get("dbname") == shared:
            options["dbname"] = own
        return connect(connection_factory=connection_factory, cursor_factory=cursor_factory, **options)

    # Test modules read the URL when imported, before the fork: redirect the
    # connection itself. SQLAlchemy calls this same module attribute.
    psycopg2.connect = connect_to_own


def _send(pipe: int, message) -> None:
    data = pickle.dumps(message)
    data = struct.pack("!I", len(data)) + data
    while data:
        data = data[os.write(pipe, data):]


def _own_capture_files(manager) -> None:
    """Siblings would share one file, and one offset in it, per captured stream.

    Swap the file under the descriptor: log handlers made while importing the
    tests keep the stream object they were given, as in a serial run.
    """
    if manager is None:
        return
    manager.suspend_global_capture(in_=False)
    captures = manager._global_capturing
    for capture in (captures.out, captures.err) if captures else ():
        if isinstance(capture, FDCapture):
            with tempfile.TemporaryFile(buffering=0) as own:
                os.dup2(own.fileno(), capture.tmpfile.fileno())


def _work(session, number: int, counter, pipe: int) -> None:
    config = session.config
    _own_capture_files(config.pluginmanager.getplugin("capturemanager"))

    class Forward:
        @pytest.hookimpl(tryfirst=True)
        def pytest_runtest_logreport(self, report):
            _send(pipe, ("report", config.hook.pytest_report_to_serializable(config=config, report=report)))

    # Only the parent reports (terminal, JUnit, results file). The session counts
    # failures and the logging plugin serves caplog, so both stay.
    keep = (session, config.pluginmanager.getplugin("logging-plugin"))
    for plugin in list(config.pluginmanager.get_plugins()):
        if plugin not in keep and hasattr(plugin, "pytest_runtest_logreport"):
            config.pluginmanager.unregister(plugin)
    config.pluginmanager.register(Forward())
    _own_postgres_database(number)
    while True:
        with counter.get_lock():
            index = counter.value
            counter.value += 1
        if index >= len(session.items):
            break
        _send(pipe, ("start", index))
        item = session.items[index]
        fresh = os.fork() if os.environ.get("DIVE_CI_FRESH") else None
        if fresh:
            _, status = os.waitpid(fresh, 0)
            if os.waitstatus_to_exitcode(status) != FINISHED:
                os._exit(1)
            continue
        config.hook.pytest_runtest_protocol(item=item, nextitem=None)
        if fresh == 0:
            os._exit(FINISHED)
    _send(pipe, ("done", None))


def _slowest_first(items) -> None:
    """So that no worker starts a long test when the others are finishing."""
    known = json.loads(Path(__file__).with_name("timings.json").read_text()).get("slowest", {})
    items.sort(key=lambda item: -known.get(f"{item.nodeid.split('::')[0]}::{item.name}", 0))


def _crashed(item, why: str):
    return pytest.TestReport(nodeid=item.nodeid, location=item.location, keywords={}, outcome="failed",
                             longrepr=why, when="call", sections=[], duration=0, start=0, stop=0)


@pytest.hookimpl(tryfirst=True)
def pytest_runtestloop(session):
    if session.config.option.collectonly:
        return None
    _wait_for_postgres()
    count = min(_workers(), len(session.items))
    if count <= 1:
        return None
    if session.testsfailed and not session.config.option.continue_on_collection_errors:
        return None  # pytest's own loop reports the collection errors
    _slowest_first(session.items)
    counter = multiprocessing.get_context("fork").Value("l", 0)
    selector = selectors.DefaultSelector()
    children = {}
    sys.stdout.flush()
    sys.stderr.flush()
    for number in range(count):
        read, write = os.pipe()
        pid = os.fork()
        if pid == 0:
            status = 1
            try:
                os.close(read)
                _work(session, number, counter, write)
                status = 0
            except BaseException:
                os.write(2, traceback.format_exc().encode())
            finally:
                os._exit(status)  # never run the parent's exit handlers twice
        os.close(write)
        children[read] = {"pid": pid, "buffer": b"", "current": None, "done": False}
        selector.register(read, selectors.EVENT_READ)

    hook = session.config.hook
    while children:
        for key, _ in selector.select():
            child = children[key.fd]
            data = os.read(key.fd, 1 << 20)
            if not data:
                selector.unregister(key.fd)
                os.close(key.fd)
                del children[key.fd]
                _, status = os.waitpid(child["pid"], 0)
                if not child["done"]:
                    why = f"test worker died (wait status {status})"
                    if child["current"] is None:
                        raise pytest.UsageError(f"{why} before its first test")
                    item = session.items[child["current"]]
                    hook.pytest_runtest_logreport(report=_crashed(item, why))
                continue
            child["buffer"] += data
            while len(child["buffer"]) >= 4:
                size = struct.unpack("!I", child["buffer"][:4])[0]
                if len(child["buffer"]) < 4 + size:
                    break
                kind, value = pickle.loads(child["buffer"][4:4 + size])
                child["buffer"] = child["buffer"][4 + size:]
                if kind == "start":
                    child["current"] = value
                elif kind == "done":
                    child["done"] = True
                else:
                    report = hook.pytest_report_from_serializable(config=session.config, data=value)
                    hook.pytest_runtest_logreport(report=report)
    if session.testsfailed:
        raise session.Failed(f"{session.testsfailed} failed")
    return True
