"""Guard: module-level mutable state is declared in app/per_worker.py.

Production runs two uvicorn workers. State kept in module globals exists
once per worker, so a lease or room written by one worker is invisible to a
request served by the other (clip preview leases rendered twice until they
moved to the shared volume). Declaring each global forces that decision.
"""
import ast
from pathlib import Path

from app.per_worker import PER_WORKER_STATE

APP = Path(__file__).resolve().parents[1] / "app"
MUTABLE_CALLS = {"dict", "set", "list", "defaultdict", "OrderedDict", "deque", "Counter",
                 "WeakValueDictionary", "WeakKeyDictionary"}
# A lock, event or thread-local only coordinates inside its own process, so a
# module-level one is per-worker state too (threading.* and asyncio.*).
SYNC_CALLS = {"Lock", "RLock", "Semaphore", "BoundedSemaphore", "Condition", "Event", "Barrier",
              "local"}


def _module(path: Path) -> str:
    parts = path.relative_to(APP).with_suffix("").parts
    return ".".join(("app",) + (parts[:-1] if parts[-1] == "__init__" else parts))


def _callee(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")


def _module_state():
    trees = {path: ast.parse(path.read_text()) for path in sorted(APP.rglob("*.py"))}
    app_classes = {node.name for tree in trees.values() for node in ast.walk(tree)
                   if isinstance(node, ast.ClassDef)}
    found = set()
    for path, tree in trees.items():
        module = _module(path)
        rebound = {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}
        for node in tree.body:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)) or node.value is None:
                continue
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            mutable = isinstance(node.value, (ast.Dict, ast.Set, ast.List)) or (
                isinstance(node.value, ast.Call) and _callee(node.value) in MUTABLE_CALLS | SYNC_CALLS | app_classes)
            for target in targets:
                if isinstance(target, ast.Name) and mutable and not target.id.isupper() \
                        and not target.id.startswith("__"):
                    found.add(f"{module}:{target.id}")
        found |= {f"{module}:{name}" for name in rebound if not name.isupper()}
    return found


def test_module_state_is_declared_per_worker():
    undeclared = sorted(_module_state() - PER_WORKER_STATE.keys())
    assert undeclared == [], (
        "Module-level state exists once per uvicorn worker. Move coordination to "
        "PostgreSQL or the shared volume, or declare why per-worker is fine in "
        f"app/per_worker.py: {undeclared}")


def test_declarations_match_existing_state():
    assert sorted(PER_WORKER_STATE.keys() - _module_state()) == []


def test_every_declaration_gives_a_reason():
    assert [key for key, why in PER_WORKER_STATE.items() if not why.strip()] == []
