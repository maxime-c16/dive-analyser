"""Application configuration"""

import os
from functools import lru_cache
from typing import List
from pydantic import ConfigDict, SecretStr
from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application settings from environment variables"""

    model_config = ConfigDict(
        env_file=".env",
        case_sensitive=False,
        extra="ignore"  # Allow extra env vars without validation errors
    )

    # Database
    database_url: str = os.getenv(
        "DATABASE_URL",
        "postgresql://diving:CHANGE_ME_USE_RUNTIME_ENV@postgres:5432/diving_analyzer_db"
    )

    # API
    api_title: str = os.getenv("API_TITLE", "Diving Analytics API")
    api_version: str = os.getenv("API_VERSION", "1.0.0")
    mac_agent_api_keys: str = os.getenv("MAC_AGENT_API_KEYS", "")
    official_message_api_token: SecretStr = SecretStr("")
    official_message_api_actor_id: int = 0
    support_read_api_token: SecretStr = SecretStr("")
    support_repair_api_token: SecretStr = SecretStr("")
    support_api_actor_id: int = 0
    cors_allow_origins: str = os.getenv("CORS_ALLOW_ORIGINS", "")

    # File paths
    legacy_mode: bool = os.getenv("LEGACY_MODE", "true").lower() == "true"
    photos_library_path: str = os.getenv("PHOTOS_LIBRARY_PATH", "/photos_library")
    data_dir: str = os.getenv("DATA_DIR", "/app/data")
    reports_dir: str = os.getenv("REPORTS_DIR", "/app/reports")
    logs_dir: str = os.getenv("LOGS_DIR", "/app/logs")
    media_cache_root: str = os.getenv("MEDIA_CACHE_ROOT", "/app/media-cache")
    # Serve verified cache files through nginx (X-Accel-Redirect) instead of
    # streaming every range read through Python. The internal URI prefix must
    # match the compose nginx `location /internal-media-cache/` mounted on
    # the same cache root.
    media_xaccel_enabled: bool = os.getenv("MEDIA_XACCEL_ENABLED", "true").lower() == "true"
    media_xaccel_prefix: str = os.getenv("MEDIA_XACCEL_PREFIX", "/internal-media-cache/")
    analysis_artifact_root: str = os.getenv("ANALYSIS_ARTIFACT_ROOT", "/app/analysis-artifacts")
    media_transform_version: str = os.getenv("MEDIA_TRANSFORM_VERSION", "ffmpeg-h264-v1")
    media_export_policy_version: str = os.getenv("MEDIA_EXPORT_POLICY_VERSION", "photos-export-v1")
    # D1 durable derivatives (HQ/light/poster): transform identity for NEW
    # derivative keys ONLY. Deliberately separate from
    # `media_transform_version` (legacy `build_media_key` input): changing
    # the legacy default would invalidate existing cache/job keys, so the
    # legacy default stays `ffmpeg-h264-v1` and derivatives carry their own
    # version (`ffmpeg-h264-web-v1` = the §1 single-pass SDR/H264 chain).
    media_derivative_transform_version: str = os.getenv(
        "MEDIA_DERIVATIVE_TRANSFORM_VERSION", "ffmpeg-h264-web-v1"
    )
    # Ordered transform versions the read path may SERVE (newest first). Empty
    # means "only media_derivative_transform_version" (the produced one). A
    # cutover lists the new version first and keeps the old one as fallback
    # until the backfill covers every clip.
    media_derivative_served_transform_versions: str = os.getenv(
        "MEDIA_DERIVATIVE_SERVED_TRANSFORM_VERSIONS", ""
    )
    # Transform versions packaged as fragmented MP4: their Light/HQ are also
    # served as byte-range HLS (adaptive). Empty turns HLS off.
    media_hls_transform_versions: str = os.getenv(
        "MEDIA_HLS_TRANSFORM_VERSIONS", "ffmpeg-h264-web-v5,ffmpeg-h264-web-v4"
    )
    # Only Apple's native HLS player (Safari, every iOS browser) reads B2
    # segments without CORS; Chrome's native player and hls.js need the PROD
    # bucket to answer CORS for the app origin. Enable once it does.
    # Comma-separated app origins the bucket's CORS rule admits. Requests
    # served on one of them get "all"; other origins (or none) get "apple".
    media_hls_cors_origins: str = os.getenv("MEDIA_HLS_CORS_ORIGINS", "")
    media_cache_max_bytes: int = int(os.getenv("MEDIA_CACHE_MAX_BYTES", str(50 * 1024 * 1024 * 1024)))
    primary_diver_name: str = os.getenv("PRIMARY_DIVER_NAME", "Maxime")
    dive_analysis_cache_ttl_seconds: int = int(os.getenv("DIVE_ANALYSIS_CACHE_TTL_SECONDS", "60"))
    # TTL bound for dataset-revision-keyed full-history payloads (analytics,
    # journey milestones). The revision key handles app-side edits/deletes;
    # the TTL alone bounds scripts that bypass ORM row events.
    analytics_cache_ttl_seconds: int = int(os.getenv("ANALYTICS_CACHE_TTL_SECONDS", "60"))
    personal_dive_value_enabled: bool = os.getenv("PERSONAL_DIVE_VALUE_ENABLED", "false").lower() == "true"
    personal_dive_value_cache_ttl_seconds: int = int(os.getenv("PERSONAL_DIVE_VALUE_CACHE_TTL_SECONDS", "120"))
    database_pool_size: int = int(os.getenv("DATABASE_POOL_SIZE", "5"))
    database_max_overflow: int = int(os.getenv("DATABASE_MAX_OVERFLOW", "2"))
    slow_query_log_ms: int = int(os.getenv("SLOW_QUERY_LOG_MS", "250"))
    slow_request_log_ms: int = int(os.getenv("SLOW_REQUEST_LOG_MS", "500"))

    # Media backbone commit endpoint (P4): environment-scoped bucket allowlist.
    # DEV and PROD remote references must never alias silently.
    media_backbone_dev_bucket: str = os.getenv("MEDIA_BACKBONE_DEV_BUCKET", "diveanalyzer-dev-media")
    media_backbone_prod_bucket: str = os.getenv("MEDIA_BACKBONE_PROD_BUCKET", "diveanalyzer-prod-media")
    media_backbone_object_prefix: str = os.getenv("MEDIA_BACKBONE_OBJECT_PREFIX", "blobs/sha256")
    media_backbone_lookup_cache_ttl_seconds: int = 30

    # P5 user authentication + B2 playback canary. Feature flags default
    # FALSE (fail closed); the legacy unauthenticated app is untouched while
    # they are off.
    user_auth_enabled: bool = os.getenv("USER_AUTH_ENABLED", "false").lower() == "true"
    b2_playback_canary_enabled: bool = os.getenv("B2_PLAYBACK_CANARY_ENABLED", "false").lower() == "true"
    # Leased poster/proxy jobs carry a short-lived signed link to the verified
    # B2 original, so the Mac transcodes from B2 instead of a Photos/iCloud
    # export (which timed out for most of the corpus).
    media_jobs_b2_source_enabled: bool = os.getenv("MEDIA_JOBS_B2_SOURCE_ENABLED", "true").lower() == "true"
    # D2 lease fencing (docs/design/media-d2-rollout.md). False during the
    # bounded SERVER-before-MAC drain: tokenless mutations are accepted ONLY
    # for claims that are themselves tokenless (pre-D2 or old-worker leases).
    # Flip to true after the Mac D2 deploy + drain so every mutation needs a
    # fencing token; the token is never optional afterwards.
    media_jobs_require_lease_token: bool = os.getenv("MEDIA_JOBS_REQUIRE_LEASE_TOKEN", "false").lower() == "true"
    # D2 ffmpeg hard timeout (seconds) for rendition transcodes. The Mac
    # worker enforces it (kill + reap + temp cleanup); the future server
    # fallback producer (D4) reuses this same bound. No unbounded ffmpeg.
    media_transcoder_timeout_seconds: int = int(os.getenv("MEDIA_TRANSCODER_TIMEOUT_SECONDS", "2700"))
    # D3b2 fenced web packages (hq/light/poster, single-pass). Default OFF:
    # no package job is queued or leased while false, and old flows stay
    # byte-identical (poster + 720p, same priorities). Activation is a
    # parent decision with a healthy capable worker (see
    # docs/design/media-d3b2-fenced-slots.md). Never flip in code.
    media_web_packages_enabled: bool = os.getenv("MEDIA_WEB_PACKAGES_ENABLED", "false").lower() == "true"
    # D3b2 broad automatic ingestion (default OFF, independent of the master
    # lease flag above). When false, newly ingested clips ALWAYS queue legacy
    # poster + 720p — even with the master flag on and a capable worker —
    # so turning the master flag on for a bounded explicit canary (small
    # allowlisted admin queue, reviewed tool, user auth) can never trigger
    # library-wide package queueing. The parent enables broad ingestion only
    # after canary proof. Never flip in code.
    media_web_packages_auto_ingest_since: str = os.getenv("MEDIA_WEB_PACKAGES_AUTO_INGEST_SINCE", "")
    media_web_packages_auto_ingest_enabled: bool = os.getenv("MEDIA_WEB_PACKAGES_AUTO_INGEST_ENABLED", "false").lower() == "true"

    # Session/cookie authority. The cookie is HttpOnly + SameSite=Strict +
    # Path=/ and Secure in every HTTPS deployment; AUTH_COOKIE_SECURE may be
    # disabled ONLY for a plain-HTTP local test environment — production
    # browser authentication requires HTTPS (Secure is never disabled merely
    # because a local HTTP dev environment exists).
    auth_cookie_name: str = os.getenv("AUTH_COOKIE_NAME", "da_session")
    auth_cookie_secure: bool = os.getenv("AUTH_COOKIE_SECURE", "true").lower() == "true"
    auth_session_ttl_seconds: int = int(os.getenv("AUTH_SESSION_TTL_SECONDS", "604800"))
    # 30-day TTL when the user checks "Keep me signed in"
    auth_session_remember_ttl_seconds: int = int(os.getenv("AUTH_SESSION_REMEMBER_TTL_SECONDS", "2592000"))

    # Bounded login brute-force protection (DB-backed, cross-worker), P6
    # two-tier repair: an aggressive per-source (client IP) cap keeps any
    # single network source from spraying guesses or holding an identifier
    # at its failure ceiling; a generous per-identifier cap bounds distributed
    # credential guessing without a durable account lock (the window rolls
    # off and any successful login clears the identifier's failure rows, so
    # a legitimate user is never non-destructively locked out).
    auth_login_max_failures: int = int(os.getenv("AUTH_LOGIN_MAX_FAILURES", "20"))
    auth_login_ip_max_failures: int = int(os.getenv("AUTH_LOGIN_IP_MAX_FAILURES", "10"))
    auth_login_failure_window_seconds: int = int(os.getenv("AUTH_LOGIN_FAILURE_WINDOW_SECONDS", "900"))

    # Bounded cleanup for expired/revoked sessions: rows older than the
    # retention window are deleted (bounded per call) after a successful
    # login. Revoked sessions must be inspectable briefly; expired ones are
    # already unusable.
    auth_session_cleanup_retention_seconds: int = int(
        os.getenv("AUTH_SESSION_CLEANUP_RETENTION_SECONDS", "86400")
    )

    # B2 playback presign (runtime credential only — never in Git; the
    # playback key is least-privilege readFiles on the PROD bucket).
    media_playback_presign_ttl_seconds: int = int(os.getenv("MEDIA_PLAYBACK_PRESIGN_TTL_SECONDS", "120"))
    # Revision playback grants only (downloads/shares/jobs keep the shorter
    # default). Bounded by b2_presign.MAX_TTL_SECONDS; a viewer's grant is
    # reused while at least half of this life remains.
    media_playback_grant_ttl_seconds: int = int(os.getenv("MEDIA_PLAYBACK_GRANT_TTL_SECONDS", "300"))
    # Web packages leased at once across the whole fleet (each agent still
    # holds at most one). 2 lets a second Mac help with a backfill.
    media_max_active_packages: int = int(os.getenv("MEDIA_MAX_ACTIVE_PACKAGES", "1"))
    # Background proof that the playback credential can read PROD media,
    # every N seconds (0 = off: every first grant HEADs its own object).
    media_playback_credential_probe_seconds: int = int(os.getenv("MEDIA_PLAYBACK_CREDENTIAL_PROBE_SECONDS", "60"))
    # A successful provider HEAD (credential can read the object) is reused
    # for this long per object and credential; 0 re-checks on every play.
    media_playback_head_cache_seconds: int = int(os.getenv("MEDIA_PLAYBACK_HEAD_CACHE_SECONDS", "300"))
    # Dedicated upload credential, separate from read-only playback.
    b2_upload_key_id: str = os.getenv("B2_UPLOAD_KEY_ID", "")
    b2_upload_key_secret: str = os.getenv("B2_UPLOAD_KEY_SECRET", "")
    b2_upload_region: str = os.getenv("B2_UPLOAD_REGION", "")
    b2_upload_endpoint_url: str = os.getenv("B2_UPLOAD_ENDPOINT_URL", "")
    b2_upload_environment: str = os.getenv("B2_UPLOAD_ENVIRONMENT", "dev")
    # Warm tier for triage review previews (session-previews/ prefix). This
    # MUST be a separate least-privilege key: the backbone upload key is
    # prefix-locked to blobs/sha256/ (see docs/features/SHARED_SESSIONS.md)
    # and cannot write anywhere else. Empty = tier inactive (local-only
    # previews, exactly as before). Runtime env only, never in Git.
    preview_b2_key_id: str = os.getenv("PREVIEW_B2_KEY_ID", "")
    preview_b2_key_secret: str = os.getenv("PREVIEW_B2_KEY_SECRET", "")
    preview_b2_region: str = os.getenv("PREVIEW_B2_REGION", "")
    preview_b2_endpoint_url: str = os.getenv("PREVIEW_B2_ENDPOINT_URL", "")
    preview_b2_bucket: str = os.getenv("PREVIEW_B2_BUCKET", "")
    b2_playback_region: str = os.getenv("B2_PLAYBACK_REGION", "")
    b2_playback_endpoint_url: str = os.getenv("B2_PLAYBACK_ENDPOINT_URL", "")
    b2_playback_key_id: str = os.getenv("B2_PLAYBACK_KEY_ID", "")
    b2_playback_key_secret: str = os.getenv("B2_PLAYBACK_KEY_SECRET", "")

    # Friend access (invite-gated self-registration + read-only role).
    # Fail closed: registration is OFF unless explicitly enabled AND at
    # least one invite code is configured. Codes are shared secrets —
    # compare-only, never logged, runtime .env only (never in Git).
    friend_registration_enabled: bool = os.getenv("FRIEND_REGISTRATION_ENABLED", "false").lower() == "true"
    friend_invite_codes: str = os.getenv("FRIEND_INVITE_CODES", "")

    # Club calendar (Task02 foundation). Default OFF: /calendar routes 404,
    # signup refuses a club_id and never touches calendar tables. Enable only
    # after all four calendar migrations and the pilot worker/source gates.
    # See docs/design/calendar/PILOT_RELEASE_CHECKLIST.md.
    calendar_enabled: bool = os.getenv("CALENDAR_ENABLED", "false").lower() == "true"
    # Task05: local hour (event timezone) of the previous-day reminder.
    calendar_reminder_hour: int = min(max(int(os.getenv("CALENDAR_REMINDER_HOUR", "18")), 0), 23)

    # Web Push (PR3 notifications-push): VAPID credentials for the push
    # fan-out that mirrors inbox rows to subscribed devices. Empty
    # defaults = push gracefully disabled (inbox + prefs keep working,
    # /push-config reports an empty publicKey). Real keys live in the
    # runtime .env only (never in Git); see .env.example.
    vapid_public_key: str = os.getenv("VAPID_PUBLIC_KEY", "")
    vapid_private_key: str = os.getenv("VAPID_PRIVATE_KEY", "")
    vapid_subject: str = os.getenv("VAPID_SUBJECT", "")

    @property
    def configured_api_keys(self) -> List[str]:
        return [key.strip() for key in self.mac_agent_api_keys.split(",") if key.strip()]

    @property
    def configured_friend_invite_codes(self) -> List[str]:
        return [code.strip() for code in self.friend_invite_codes.split(",") if code.strip()]

    @property
    def cors_origins(self) -> List[str]:
        return [origin.strip().rstrip("/") for origin in self.cors_allow_origins.split(",") if origin.strip()]

    # Deposit batches ("Récupérer mes plongeons"): clips the mac-agent or an
    # admin deposits for another account stay private + pending until the
    # owner accepts them. The machine-key sync carries no user identity, so
    # the depositor is resolved from this operator account (empty = unknown
    # depositor, legacy behaviour for unowned divers is unchanged).
    ingest_depositor_email: str = os.getenv("INGEST_DEPOSITOR_EMAIL", "")
    # Batch email (free Gmail SMTP maintainer account + app password).
    # Empty host = sending disabled (outbox rows stay pending, inbox + push
    # keep working). Secrets live in the runtime env only, never in Git.
    smtp_host: str = os.getenv("SMTP_HOST", "")
    smtp_port: int = int(os.getenv("SMTP_PORT", "587"))
    smtp_user: str = os.getenv("SMTP_USER", "")
    smtp_password: str = os.getenv("SMTP_PASSWORD", "")
    email_from: str = os.getenv("EMAIL_FROM", "")
    # Absolute public URL used for email buttons and poster fallbacks.
    app_public_url: str = os.getenv("APP_PUBLIC_URL", "")
    # Delay between a deposit batch and its email, so posters generated by
    # the mac-agent can join as thumbnails (minutes).
    batch_email_delay_minutes: int = int(os.getenv("BATCH_EMAIL_DELAY_MINUTES", "45"))
    # Magic-link claim token lifetime (seconds, default 7 days).
    claim_token_ttl_seconds: int = int(os.getenv("CLAIM_TOKEN_TTL_SECONDS", "604800"))
    # Delivery email as a session recap (who else dived, one-tap reactions)
    # instead of the "N plongeons à récupérer" list. Off until reviewed.
    session_email_enabled: bool = os.getenv("SESSION_EMAIL_ENABLED", "false").lower() in ("1", "true", "yes")
    # The Monday "Ta semaine" email alone, without the other member emails
    # SESSION_EMAIL_ENABLED turns on (session recap, vote, next session...).
    weekly_email_enabled: bool = os.getenv("WEEKLY_EMAIL_ENABLED", "false").lower() in ("1", "true", "yes")
    # Copy of every member email to the administrators: "hourly" digest or "off".
    admin_email_mirror: str = os.getenv("ADMIN_EMAIL_MIRROR", "hourly").strip().lower()
    # Diver invitation-link lifetime (seconds, default 7 days). These are
    # pure bearer credentials that create an account and grant diver
    # ownership, so keep this short and revoke links you do not recognise.
    diver_invite_ttl_seconds: int = int(os.getenv("DIVER_INVITE_TTL_SECONDS", "604800"))

    # Shared sessions (docs/features/SHARED_SESSIONS.md). Default OFF: every
    # route 404s and no reconciliation runs. Videos land in a dedicated B2
    # bucket (read-only key, runtime env only, never the prod media key).
    shared_sessions_enabled: bool = os.getenv("SHARED_SESSIONS_ENABLED", "false").lower() == "true"
    session_detection_enabled: bool = os.getenv("SESSION_DETECTION_ENABLED", "false").lower() == "true"
    # Diver appearance vectors and automatic assignment. false stops both at once.
    diver_identity_enabled: bool = os.getenv("DIVER_IDENTITY_ENABLED", "true").lower() == "true"
    session_detection_auto_start: bool = os.getenv("SESSION_DETECTION_AUTO_START", "true").lower() == "true"
    shared_sessions_owner_email: str = os.getenv("SHARED_SESSIONS_OWNER_EMAIL", "")
    sessions_b2_bucket: str = os.getenv("SESSIONS_B2_BUCKET", "diveanalyzer-sessions")
    sessions_b2_inbox_prefix: str = os.getenv("SESSIONS_B2_INBOX_PREFIX", "inbox/")
    sessions_b2_region: str = os.getenv("SESSIONS_B2_REGION", "eu-central-003")
    sessions_b2_endpoint_url: str = os.getenv("SESSIONS_B2_ENDPOINT_URL", "")
    sessions_b2_key_id: str = os.getenv("SESSIONS_B2_KEY_ID", "")
    sessions_b2_key_secret: str = os.getenv("SESSIONS_B2_KEY_SECRET", "")
    # HMAC secret of the B2 Event Notification rule (hmacSha256SigningSecret).
    sessions_b2_event_secret: str = os.getenv("SESSIONS_B2_EVENT_SECRET", "")
    sessions_reconcile_seconds: int = int(os.getenv("SESSIONS_RECONCILE_SECONDS", "600"))
    # A 30-75 min session is watched with many Range requests on the same
    # signed URL; the player re-requests a fresh one if it still expires.
    sessions_playback_ttl_seconds: int = int(os.getenv("SESSIONS_PLAYBACK_TTL_SECONDS", "14400"))
    # Same bot as ops/funnel-watchdog.sh; empty = Telegram disabled.
    sessions_telegram_bot_token: str = os.getenv("SESSIONS_TELEGRAM_BOT_TOKEN", "")
    sessions_telegram_chat_id: str = os.getenv("SESSIONS_TELEGRAM_CHAT_ID", "")

    # Cache settings
    cache_ttl_seconds: int = 3600  # 1 hour default


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance"""
    return Settings()
