-- Additive store for acknowledged personal clip suggestions.
BEGIN;
SET LOCAL lock_timeout = '3s';
SET LOCAL statement_timeout = '30s';

CREATE TABLE IF NOT EXISTS personal_clip_suggestions (
    owner_user_id integer NOT NULL REFERENCES app_users(id) ON DELETE CASCADE,
    diver_id integer NOT NULL REFERENCES divers(id) ON DELETE CASCADE,
    candidate_id integer NOT NULL REFERENCES session_clip_candidates(id) ON DELETE CASCADE,
    provenance varchar(64) NOT NULL,
    video_id integer NOT NULL REFERENCES session_videos(id) ON DELETE CASCADE,
    revision integer NOT NULL,
    etag varchar(80) NOT NULL,
    start_s double precision NOT NULL,
    end_s double precision NOT NULL,
    detection_s double precision NOT NULL,
    detector_stamp text NOT NULL,
    PRIMARY KEY (owner_user_id, diver_id, candidate_id, provenance)
);

CREATE INDEX IF NOT EXISTS ix_personal_clip_suggestions_candidate
    ON personal_clip_suggestions (candidate_id);

CREATE INDEX IF NOT EXISTS ix_personal_clip_suggestions_diver
    ON personal_clip_suggestions (diver_id);
CREATE INDEX IF NOT EXISTS ix_personal_clip_suggestions_video
    ON personal_clip_suggestions (video_id);

COMMIT;
