-- Assignments feature. Run once in the Supabase SQL editor (or psql).
-- Assumes the existing tables: teachers(id), classrooms(id, teacher_id), students(id, classroom_id).

CREATE TABLE IF NOT EXISTS assignments (
    id          BIGSERIAL PRIMARY KEY,
    teacher_id  BIGINT NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
    title       TEXT   NOT NULL CHECK (length(title) BETWEEN 1 AND 200),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS assignments_teacher_idx ON assignments (teacher_id, created_at DESC);

CREATE TABLE IF NOT EXISTS assignment_classrooms (
    assignment_id BIGINT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    classroom_id  BIGINT NOT NULL REFERENCES classrooms(id)  ON DELETE CASCADE,
    PRIMARY KEY (assignment_id, classroom_id)
);

-- One row per (assignment, student). "excluded" = absent / not taking part; the row is kept
-- so the teacher can include the student again later.
CREATE TABLE IF NOT EXISTS submissions (
    id              BIGSERIAL PRIMARY KEY,
    assignment_id   BIGINT NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    student_id      BIGINT NOT NULL REFERENCES students(id)    ON DELETE CASCADE,
    status          TEXT   NOT NULL DEFAULT 'pending'
                    CHECK (status IN ('pending', 'excluded', 'captured', 'analyzed', 'failed')),
    text_source     TEXT   NOT NULL DEFAULT 'ocr' CHECK (text_source IN ('ocr', 'manual')),
    ocr_text        TEXT,
    ocr_confidence  NUMERIC(5,1),
    word_count      INTEGER,
    overall_score   NUMERIC(5,1),
    band            TEXT CHECK (band IN ('low', 'mid', 'high')),
    confidence      TEXT CHECK (confidence IN ('low', 'moderate')),
    notes           TEXT,
    error           TEXT,
    analyzed_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (assignment_id, student_id)
);
CREATE INDEX IF NOT EXISTS submissions_assignment_idx ON submissions (assignment_id);

CREATE TABLE IF NOT EXISTS submission_pages (
    id            BIGSERIAL PRIMARY KEY,
    submission_id BIGINT  NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    page_no       INTEGER NOT NULL,
    file_name     TEXT    NOT NULL,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (submission_id, page_no)
);

CREATE TABLE IF NOT EXISTS submission_results (
    submission_id BIGINT NOT NULL REFERENCES submissions(id) ON DELETE CASCADE,
    detector      TEXT   NOT NULL,
    description   TEXT,
    score         NUMERIC(5,1),
    error         TEXT,
    PRIMARY KEY (submission_id, detector)
);

-- Defence in depth: the app talks to Postgres directly and checks ownership itself,
-- but turning RLS on blocks access through Supabase's public REST API.
ALTER TABLE assignments           ENABLE ROW LEVEL SECURITY;
ALTER TABLE assignment_classrooms ENABLE ROW LEVEL SECURITY;
ALTER TABLE submissions           ENABLE ROW LEVEL SECURITY;
ALTER TABLE submission_pages      ENABLE ROW LEVEL SECURITY;
ALTER TABLE submission_results    ENABLE ROW LEVEL SECURITY;
