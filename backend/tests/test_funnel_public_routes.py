"""The public (Funnel) proxy must let signed-out visitors reach every public page.

Its `location /` bounces any request without a session to /login before the
SPA loads. A page the app serves without an account (invitation, claim,
email reaction, shared links) therefore needs its own exact `location` in
ops/tailscale/nginx.conf, and so does every API call that page makes before
the visitor has a session. /invite was missing for months: every invitation
link opened the login page, friends signed up through /register and their
already-labelled dives never reached them.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FUNNEL = (ROOT / "ops/tailscale/nginx.conf").read_text()
ROUTER = (ROOT / "frontend/src/router.tsx").read_text()


def _public_locations() -> set[str]:
    """Exact and prefix locations that skip auth_request (proxy_pass only)."""
    public = set()
    for match in re.finditer(r"location (=|\^~) (\S+) \{(.*?)\n    \}", FUNNEL, re.S):
        if "auth_request" not in match.group(3):
            public.add(match.group(2))
    return public


def _allowed(path: str, public: set[str]) -> bool:
    return path in public or any(path.startswith(p) for p in public if p.endswith("/"))


def test_every_signed_out_spa_page_passes_the_public_proxy():
    # Routes declared in <Routes> before the authenticated catch-all and not
    # wrapped in a guard: the pages a visitor without a session can open.
    pages = [
        page
        for page in re.findall(r'<Route path="(/[^"]*)" element=\{<RouteErrorBoundary>', ROUTER)
        if page != "/evaluations-demo"  # dev build only (import.meta.env.DEV)
    ]
    assert "/invite" in pages and "/claim" in pages, pages
    public = _public_locations()
    for page in pages:
        static = page.split("/:")[0]
        probe = static if not page.endswith("Id") else static + "/x"
        assert _allowed(probe, public) or _allowed(static + "/", public), (
            f"{page} is a signed-out page but the Funnel proxy sends it to /login"
        )


def test_signed_out_api_calls_pass_the_public_proxy():
    public = _public_locations()
    for path in (
        "/api/v1/auth/login",
        "/api/v1/auth/register",
        "/api/v1/auth/invite/peek",
        "/api/v1/auth/register-invite",
        "/api/v1/deposits/claim/peek",
        "/api/v1/deposits/claim/redeem",
        "/api/v1/email-actions/reaction",
        "/api/v1/email-actions/interest",
    ):
        assert _allowed(path, public), f"{path} is called without a session but is gated"


def test_member_pages_stay_behind_the_gate():
    public = _public_locations()
    for path in ("/dives", "/admin", "/", "/api/v1/dives", "/api/v1/deposits/pending"):
        assert not _allowed(path, public), path
