-- Teacher-owned custom detector APIs. Run after the teachers table exists.
-- Assignment tables from 001_assignments.sql are used by the optional assignment integration below.
CREATE TABLE IF NOT EXISTS custom_detectors (
    id                BIGSERIAL PRIMARY KEY,
    teacher_id        BIGINT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
    name              TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 60),
    description       TEXT NOT NULL DEFAULT '' CHECK (length(description) <= 200),
    url               TEXT NOT NULL,
    auth_type         TEXT NOT NULL DEFAULT 'none' CHECK (auth_type IN ('none', 'bearer', 'header')),
    auth_header_name  TEXT,
    secret_encrypted  TEXT,
    request_format    TEXT NOT NULL DEFAULT 'json' CHECK (request_format IN ('json', 'form')),
    text_field        TEXT NOT NULL,
    extra_body        JSONB NOT NULL DEFAULT '{}'::jsonb,
    score_path        TEXT NOT NULL,
    score_scale       TEXT NOT NULL DEFAULT '0-1' CHECK (score_scale IN ('0-1', '0-100')),
    invert            BOOLEAN NOT NULL DEFAULT FALSE,
    max_chars         INTEGER NOT NULL DEFAULT 5000 CHECK (max_chars BETWEEN 1 AND 20000),
    timeout_s         INTEGER NOT NULL DEFAULT 20 CHECK (timeout_s BETWEEN 1 AND 30),
    enabled           BOOLEAN NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (teacher_id, name)
);

CREATE INDEX IF NOT EXISTS custom_detectors_teacher_idx
    ON custom_detectors (teacher_id, created_at DESC);

ALTER TABLE custom_detectors ENABLE ROW LEVEL SECURITY;

CREATE TABLE IF NOT EXISTS assignment_detectors (
    assignment_id      BIGINT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    custom_detector_id BIGINT NOT NULL REFERENCES custom_detectors(id) ON DELETE CASCADE,
    PRIMARY KEY (assignment_id, custom_detector_id)
);

ALTER TABLE assignment_detectors ENABLE ROW LEVEL SECURITY;

ALTER TABLE submission_results
    ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'Built-in';
ALTER TABLE submission_results DROP CONSTRAINT IF EXISTS submission_results_pkey;
ALTER TABLE submission_results
    ADD CONSTRAINT submission_results_pkey PRIMARY KEY (submission_id, detector, source);

CREATE TABLE IF NOT EXISTS custom_detector_limits (
    teacher_id     BIGINT PRIMARY KEY REFERENCES teachers(id) ON DELETE CASCADE,
    detector_count SMALLINT NOT NULL CHECK (detector_count BETWEEN 0 AND 5)
);

ALTER TABLE custom_detector_limits ENABLE ROW LEVEL SECURITY;

CREATE OR REPLACE FUNCTION enforce_custom_detector_limit()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
DECLARE
    current_count SMALLINT;
BEGIN
    INSERT INTO public.custom_detector_limits AS limits (teacher_id, detector_count)
    VALUES (NEW.teacher_id, 1)
    ON CONFLICT (teacher_id) DO UPDATE
        SET detector_count = limits.detector_count + 1
        WHERE limits.detector_count < 5
    RETURNING detector_count INTO current_count;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'A teacher may save at most five custom detectors'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE OR REPLACE FUNCTION release_custom_detector_slot()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, public
AS $$
BEGIN
    UPDATE public.custom_detector_limits
    SET detector_count = GREATEST(detector_count - 1, 0)
    WHERE teacher_id = OLD.teacher_id;
    RETURN OLD;
END;
$$;

DROP TRIGGER IF EXISTS custom_detectors_limit ON custom_detectors;
CREATE TRIGGER custom_detectors_limit
    BEFORE INSERT ON custom_detectors
    FOR EACH ROW EXECUTE FUNCTION enforce_custom_detector_limit();

DROP TRIGGER IF EXISTS custom_detectors_release_slot ON custom_detectors;
CREATE TRIGGER custom_detectors_release_slot
    AFTER DELETE ON custom_detectors
    FOR EACH ROW EXECUTE FUNCTION release_custom_detector_slot();
