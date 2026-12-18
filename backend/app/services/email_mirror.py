"""Administrators see every member email: one digest an hour, failures sooner.

``record`` runs after each member send (``email_service.send_message`` with
``mirror=``). It uses its own short session, so it never touches the
caller's transaction, and it never raises: a missing table (migration not yet
applied) or a database hiccup only costs the copy, never the email.

``digest`` gathers what is not mirrored yet into one email in the club look.
Each original rides along as an attached message, so the administrator opens
exactly what the member received, pictures included. The member's personal
tokens (one-tap reactions, sign-in links: ``#t=…``) are replaced before the
copy is stored, so nothing in a digest can act as the member. A failure is
sent on the next pass; successes wait until an hour after the previous digest.
"""
import logging
import re
from datetime import datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from typing import Callable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.sent_email import SentEmail
from app.models.user_auth import AppUser

logger = logging.getLogger(__name__)

EVERY = timedelta(hours=1)
MAX_ATTACHED = 20          # originals attached to one digest; the rest are listed
BATCH = 200                # rows one digest carries, oldest first; the rest wait for the next pass
KEEP_SUMMARY = timedelta(days=90)
KINDS = {
    "club:week": "Ta semaine", "club:reactions": "Réactions", "club:vote": "Vote du jour", "club:result": "Résultat du vote",
    "club:next_session": "Prochaine séance", "club:then_now": "Avant / maintenant",
    "session": "Séance en ligne", "batch": "Plongeons déposés", "invite": "Invitation",
    "calendar": "Nouvelle séance (calendrier)",
}


_TOKEN = re.compile(r"(#t=)[A-Za-z0-9_\-.%~]+")
DISABLED = "copie-admin"


def disarmed(message: EmailMessage) -> bytes:
    """The message as sent, with every personal link token replaced."""
    copy = message_from_bytes(message.as_bytes(policy=policy.SMTP), policy=policy.default)
    for part in copy.walk():
        if part.is_multipart() or part.get_content_type() not in ("text/html", "text/plain"):
            continue
        text = part.get_content()
        safe = _TOKEN.sub(rf"\g<1>{DISABLED}", text)
        if safe != text:
            part.set_content(safe, subtype=part.get_content_subtype(), charset="utf-8")
    return copy.as_bytes(policy=policy.SMTP)


def enabled() -> bool:
    return get_settings().admin_email_mirror != "off"


def _session_factory() -> Callable[[], Session]:
    from app.database import SessionLocal
    return SessionLocal


def record(kind: str, user_id: Optional[int], to_name: str, message: EmailMessage, ok: bool, error: str = "",
           session_factory: Optional[Callable[[], Session]] = None) -> None:
    if not enabled():
        return
    db = None
    try:
        db = (session_factory or _session_factory())()
        db.add(SentEmail(kind=kind[:32], user_id=user_id, to_name=(to_name or "")[:120],
                         subject=str(message.get("Subject", ""))[:300], ok=ok, error=(error or None) and error[:120],
                         raw=disarmed(message)))
        db.commit()
    except Exception as exc:
        if db is not None:
            db.rollback()
        logger.warning("email mirror: could not record a %s email (%s)", kind, type(exc).__name__)
    finally:
        if db is not None:
            db.close()


def _admins(db: Session) -> list[AppUser]:
    from app.services.club_followups import is_test_account

    return [admin for admin in db.execute(select(AppUser).where(
        AppUser.is_admin.is_(True), AppUser.is_active.is_(True), AppUser.email.isnot(None))).scalars()
        if not is_test_account(admin)]


def due(db: Session, now: datetime) -> list[SentEmail]:
    """What the next digest carries, oldest first; empty when nothing is due yet."""
    pending = list(db.execute(select(SentEmail).where(SentEmail.mirrored_at.is_(None))
                              .order_by(SentEmail.sent_at, SentEmail.id).limit(BATCH)).scalars())
    if not pending:
        return []
    if any(not row.ok for row in pending):
        return pending
    last = db.execute(select(SentEmail.mirrored_at).where(SentEmail.mirrored_at.isnot(None))
                      .order_by(SentEmail.mirrored_at.desc()).limit(1)).scalar()
    return pending if last is None or now - last >= EVERY else []


def render(rows: list[SentEmail], app_url: str) -> EmailMessage:
    from app.services import club_emails

    failed = [row for row in rows if not row.ok]
    mail = club_emails._Mail(club_emails.STYLE, "Copie admin des mails envoyés aux membres")
    if failed:
        mail.say(f"⚠️ {len(failed)} envoi{'s' if len(failed) > 1 else ''} en échec.")
    mail.lines([(row.to_name or f"compte {row.user_id}",
                 f"{KINDS.get(row.kind, row.kind)} · {row.sent_at:%d/%m %H:%M} UTC · "
                 + ("envoyé" if row.ok else f"ÉCHEC {row.error or ''}".strip()) + f" · {row.subject}")
                for row in rows])
    attached = [row for row in rows if row.raw][:MAX_ATTACHED]
    if attached:
        more = len([row for row in rows if row.raw]) - len(attached)
        mail.note(f"Les mails tels que reçus sont en pièces jointes{f' ({more} non joints)' if more > 0 else ''}. "
                  "Leurs liens personnels sont désactivés.")
    subject = (f"⚠️ {len(failed)} échec(s) · " if failed else "") + f"{len(rows)} mail{'s' if len(rows) > 1 else ''} envoyé{'s' if len(rows) > 1 else ''}"
    message = mail.build(f"Copie admin · {subject}", "Bonjour", f"{app_url}/admin")
    for row in attached:
        original = message_from_bytes(row.raw, policy=policy.default)
        message.add_attachment(original, filename=f"{row.kind.replace(':', '-')}-{row.id}.eml")
    return message


def send_digest(db: Session, now: datetime, app_url: str, send) -> int:
    """Send the due digest to every administrator; returns the rows it carried.

    The digest is the club's log of member emails, not a per-reader inbox: it
    is done once one administrator has it. Holding rows until every address
    succeeds would resend a growing digest hourly to the others while one
    address is dead; when none succeeds, the rows wait for the next pass."""
    rows = due(db, now)
    admins = _admins(db)
    if not rows or not admins:
        return 0
    message = render(rows, app_url)
    delivered = False
    for admin in admins:
        ok, _error = send(message, admin.email)
        delivered = delivered or ok
    if not delivered:
        db.rollback()
        return 0
    for row in rows:
        row.mirrored_at, row.raw = now, None
    db.query(SentEmail).filter(SentEmail.mirrored_at.isnot(None), SentEmail.sent_at < now - KEEP_SUMMARY).delete()
    db.commit()
    return len(rows)
