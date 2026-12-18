"""What happens right after someone creates their own account.

1. The team sends them a welcome message (official conversation), so their
   first visit has an explanation waiting in Messages.
2. Every active administrator gets an inbox row (and push) pointing at that
   conversation, so they can follow up in the same thread.
3. The operator Telegram chat gets a short line, when configured.

Everything here is best-effort: a failure is logged and never fails or rolls
back the signup that triggered it.
"""
import logging
import uuid
from typing import Optional

from fastapi import BackgroundTasks
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.user_auth import AppUser

logger = logging.getLogger(__name__)

VIA_CODE = "code"
VIA_INVITE = "invite"
VIA_SESSION = "session"
_VIA_LABELS = {VIA_CODE: "code d’invitation", VIA_INVITE: "lien d’invitation", VIA_SESSION: "page de séance"}
_WELCOME_NAMESPACE = uuid.UUID("6f1d3c52-9a43-4f7e-9d0c-6b9e0f3a2c11")

WELCOME_FR = (
    "Bonjour {name}, bienvenue sur Dive Analyser !\n\n"
    "Dès maintenant, vous pouvez regarder les plongeons partagés dans Bibliothèque "
    "(ou faire défiler la sélection dans Pour vous), réagir et commenter.\n\n"
    "Vos propres plongeons se retrouvent dans Bibliothèque → Mes plongeons (via Filtres sur mobile) : "
    "ils arrivent dès que les vidéos de séance du club sont découpées et attribuées à votre profil, "
    "ou quand vous utilisez Ajouter des vidéos.\n\n"
    "Pour commencer, passez dans Compte pour ajouter une photo et activer les notifications.\n\n"
    "Une question ou une idée ? Répondez simplement à ce message, toute l’équipe vous lit ici."
)
WELCOME_EN = (
    "Hi {name}, welcome to Dive Analyser!\n\n"
    "Right now, you can watch shared dives in Library (or scroll through For You), react, and comment.\n\n"
    "Your own dives appear in Library → My dives (under Filters on mobile): they arrive once club "
    "session videos are cut into clips and assigned to you, or whenever you use Add videos.\n\n"
    "To get started, open Account to add a profile photo and turn on notifications.\n\n"
    "Have a question or an idea? Just reply to this message and the team will get back to you here."
)
ADMIN_TITLE = "Nouveau membre : {name}"
ADMIN_BODY = "Compte créé via {via}{club}. Message de bienvenue envoyé ; poursuivez dans la conversation."
TELEGRAM_TEXT = "Nouveau membre : {name} (#{id})\nVia : {via}{club}\nCompte : {admin_url}"


def prefers_english(accept_language: Optional[str]) -> bool:
    """First listed language decides; anything not English gets French."""
    first = (accept_language or "").split(",")[0].strip().lower()
    return first.startswith("en")


def _team_actor(db: Session) -> Optional[AppUser]:
    actor_id = int(get_settings().official_message_api_actor_id or 0)
    actor = db.get(AppUser, actor_id) if actor_id else None
    if actor is not None and actor.is_active and actor.is_admin:
        return actor
    return (
        db.query(AppUser)
        .filter(AppUser.is_admin.is_(True), AppUser.is_active.is_(True))
        .order_by(AppUser.id)
        .first()
    )


def send_welcome(db: Session, user: AppUser, *, english: bool,
                 background_tasks: Optional[BackgroundTasks] = None) -> Optional[int]:
    """Official welcome message to ``user``; returns the conversation id.

    The retry key is derived from the user id, so a repeat call never sends
    a second welcome.
    """
    from app.api.v1.messages import SendInput, send_message, start_team

    actor = _team_actor(db)
    if actor is None or actor.id == user.id:
        return None
    body = (WELCOME_EN if english else WELCOME_FR).format(name=user.display_name)
    conv = start_team(db, actor, user.id)
    client_id = uuid.uuid5(_WELCOME_NAMESPACE, f"welcome:{user.id}")
    send_message(conv.id, SendInput(client_id=client_id, body=body),
                 background_tasks or BackgroundTasks(), actor, db)
    return conv.id


def notify_admins(db: Session, user: AppUser, *, via: str, club_name: Optional[str],
                  conversation_id: Optional[int],
                  background_tasks: Optional[BackgroundTasks] = None) -> int:
    from app.services import notification_service

    club = f" · {club_name}" if club_name else ""
    title = ADMIN_TITLE.format(name=user.display_name)
    body = ADMIN_BODY.format(via=_VIA_LABELS.get(via, via), club=club)
    admins = (
        db.query(AppUser.id)
        .filter(AppUser.is_admin.is_(True), AppUser.is_active.is_(True), AppUser.id != user.id)
        .all()
    )
    rows = []
    for (admin_id,) in admins:
        row = notification_service.create(
            db, user_id=admin_id, type="new_member", title=title, body=body,
            conversation_id=conversation_id, defer_push=True,
        )
        if row is not None:
            rows.append(row)
    if background_tasks is not None:
        notification_service.schedule_push(background_tasks, rows)
    else:
        from app.services import push_service

        push_service.fanout_for_rows(db, rows)
    return len(rows)


def notify_telegram(user_id: int, display_name: str, *, via: str, club_name: Optional[str]) -> bool:
    from app.services import telegram

    if not telegram.configured():
        return False
    base = get_settings().app_public_url.rstrip("/")
    club = f" · {club_name}" if club_name else ""
    return telegram.send(TELEGRAM_TEXT.format(
        name=display_name, id=user_id, via=_VIA_LABELS.get(via, via), club=club,
        admin_url=f"{base}/admin/users/{user_id}",
    ))


def member_joined(db: Session, user: AppUser, *, via: str, club_name: Optional[str] = None,
                  accept_language: Optional[str] = None,
                  background_tasks: Optional[BackgroundTasks] = None,
                  telegram: bool = True) -> None:
    """Run every post-signup step; each one is independent and best-effort."""
    conversation_id = None
    try:
        conversation_id = send_welcome(db, user, english=prefers_english(accept_language),
                                       background_tasks=background_tasks)
    except Exception:
        _recover(db)
        logger.exception("welcome message failed for user %s", user.id)
    try:
        notify_admins(db, user, via=via, club_name=club_name, conversation_id=conversation_id,
                      background_tasks=background_tasks)
    except Exception:
        _recover(db)
        logger.exception("new member admin alert failed for user %s", user.id)
    if not telegram:
        return
    if background_tasks is not None:
        # Telegram is a blocking HTTP call: keep it off the request path.
        background_tasks.add_task(_telegram_safely, user.id, user.display_name, via, club_name)
    else:
        _telegram_safely(user.id, user.display_name, via, club_name)


def _telegram_safely(user_id: int, display_name: str, via: str, club_name: Optional[str]) -> None:
    try:
        notify_telegram(user_id, display_name, via=via, club_name=club_name)
    except Exception:
        logger.exception("new member telegram alert failed for user %s", user_id)


def _recover(db: Session) -> None:
    try:
        db.rollback()
    except Exception:
        pass
