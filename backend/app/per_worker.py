"""Module-level state that lives in one uvicorn worker process.

Production runs two workers (docker-compose.yml), so anything below exists
twice and a request can land on either copy. Each entry says why that is
acceptable. Coordination between requests (leases, rooms, counters that must
agree) belongs in PostgreSQL or on the shared volume instead.

tests/test_per_worker_state.py fails on module-level mutable state missing
from this list, and on entries that no longer exist.
"""

PER_WORKER_STATE = {
    # Caches: every entry expires or is re-derived, so a miss on the other
    # worker only costs a lookup.
    "app.api.v1.media:_backbone_id_cache": "TTL cache of revision ids",
    "app.services.b2_presign:_head_ok_cache": "TTL cache of B2 HEAD results",
    "app.services.b2_presign:_playback_reuse": "TTL reuse of presigned playback URLs",
    "app.services.b2_presign:_credential_proof": "TTL proof that the B2 key works",
    "app.services.clip_previews:_manifest_cache": "re-read when the manifest file changes",
    "app.services.dataset_cache:_store": "TTL cache keyed by dataset revision",
    "app.services.hls_index:_cache": "fragment index of immutable blobs",
    "app.services.hls_index:_cached_segments": "size counter for that index cache",
    "app.services.hls_index:_inflight": "de-duplicates builds within this worker only",
    "app.services.personal_dive_value:_recent_values_cache": "short TTL cache",
    "app.api.v1.calendar:_schema_ready": "schema probe result, re-checked per worker",
    "app.api.v1.meet_results:_schema_ready": "schema probe result, re-checked per worker",
    "app.services.evaluation_access:_table_state": "schema probe result, re-checked per worker",
    # Clients and handles: built lazily, identical in both workers.
    "app.services.b2_presign:_presign_client": "B2 client",
    "app.services.b2_presign:_presign_client_fingerprint": "B2 client cache key",
    "app.services.clip_previews:_b2_upload_client": "B2 client",
    "app.services.clip_previews:_b2_upload_fingerprint": "B2 client cache key",
    "app.services.session_videos:_client": "B2 client",
    "app.services.session_videos:_client_fingerprint": "B2 client cache key",
    "app.services.audit_log:_audit_logger": "logger handle",
    "app.api.v1.videos:journey_service": "stateless service object",
    "app.database:engine_kwargs": "engine options built once at import",
    # Scan cursors: each worker resumes its own rotation; work stays correct,
    # a window may only be visited by both workers.
    "app.services.clip_previews:_scan_offset": "rotating scan cursor",
    "app.services.clip_previews:_backfill_candidate_after": "rotating scan cursor",
    "app.services.clip_previews:_lru_shard_cursor": "rotating scan cursor",
    "app.services.clip_previews:_preview_reclaim_start_after": "rotating scan cursor",
    "app.services.session_clip_triage:_reclaim_scan_after_id": "rotating scan cursor",
    "app.services.session_images:_retry_cursor": "rotating scan cursor",
    "app.services.session_images:_scan_cursor": "rotating scan cursor",
    "app.services.session_videos:_reconcile_start_after": "rotating scan cursor",
    "app.services.upload_queue:_last_cleanup": "throttle; cleanup may run once per worker",
    # Locks guard one process's own threads, so each worker needs its own.
    # Every lock below protects a per-worker entry declared above or below.
    "app.api.v1.media:_backbone_id_cache_lock": "guards _backbone_id_cache",
    "app.api.v1.media_playback:_granted_pairs_lock": "guards _granted_pairs",
    "app.services.b2_presign:_credential_proof_lock": "guards _credential_proof",
    "app.services.b2_presign:_credentials_client_lock": "guards the B2 client build",
    "app.services.b2_presign:_head_ok_lock": "guards _head_ok_cache",
    "app.services.b2_presign:_playback_reuse_lock": "guards _playback_reuse",
    "app.services.clip_previews:_b2_client_lock": "guards the B2 upload client build",
    "app.services.dataset_cache:_lock": "guards _store",
    "app.services.hls_index:_cache_lock": "guards the fragment index cache",
    "app.services.personal_dive_value:_recent_values_cache_lock": "guards _recent_values_cache",
    "app.services.session_images:_retry_lock": "guards _retry_cursor",
    "app.services.session_videos:_client_lock": "guards the B2 client build",
    "app.api.v1.judge_rooms:lock": "guards rooms (BROKEN across workers, see below)",
    # Concurrency caps on CPU or bandwidth heavy work. Each worker enforces
    # its own cap, so the machine-wide ceiling is twice the number written.
    "app.api.v1.meet_results:_parse_slots": "caps concurrent meet result imports per worker",
    "app.services.session_images:_slots": "caps concurrent frame extractions per worker",
    "app.services.session_videos:_download_checks": "caps concurrent download URL checks per worker",
    "app.services.session_videos:_probe_slots": "caps concurrent ffprobe runs per worker",
    # Per-worker diagnostics, reported as such.
    "app.api.v1.media_playback:_granted_pairs": "feeds the per-worker grant_refreshes metric",
    "app.services.xray:loop_lag": "measures this worker's event loop",
    "app.services.sync_status:_status_tracker": "sync websocket tracker (unused by the app)",
    "app.services.sync_status:_ws_manager": "sync websocket tracker (unused by the app)",
    # Known broken with two workers: a room created on one worker is not
    # found by guests served by the other. The feature is unused.
    "app.services.judge_room:rooms": "BROKEN across workers; move to PostgreSQL or remove",
}
