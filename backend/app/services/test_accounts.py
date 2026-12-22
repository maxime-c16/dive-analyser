"""Accounts of the automated E2E suite.

It signs in as e2e-regression@local (docs/audits/UI-U8…): a real login on the
real database, but nobody's club mate. Its taps are tests, it gets no email,
and members never meet it in search, the directory or the rankings.
"""
from sqlalchemy import func, or_, select

from app.models.user_auth import AppUser

TEST_EMAIL_SUFFIXES = ("@local",)


def test_account_ids():
    """Subquery of the test accounts' user ids."""
    return select(AppUser.id).where(or_(*[func.lower(AppUser.email).like(f"%{suffix}")
                                          for suffix in TEST_EMAIL_SUFFIXES]))


def is_test_account(user: AppUser) -> bool:
    return (user.email or "").lower().endswith(TEST_EMAIL_SUFFIXES)


def listed_clause(viewer_id=None, account=AppUser.id):
    """Accounts to show to ``viewer_id``: a test account only ever sees itself."""
    listed = account.not_in(test_account_ids())
    return listed if viewer_id is None else or_(listed, account == viewer_id)
