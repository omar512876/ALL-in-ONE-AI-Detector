-- Replace persisted page-photo references with text-only OCR review rows.
-- On application startup, the app removes legacy random-name JPEGs under instance/uploads/.
BEGIN;

DELETE FROM submission_pages;

ALTER TABLE submission_pages DROP COLUMN IF EXISTS file_name;
ALTER TABLE submission_pages
    ADD COLUMN IF NOT EXISTS page_text TEXT NOT NULL DEFAULT '';
ALTER TABLE submission_pages
    ALTER COLUMN page_text DROP DEFAULT;
ALTER TABLE submission_pages
    ADD COLUMN IF NOT EXISTS ocr_confidence NUMERIC(5,1);

ALTER TABLE submissions DROP CONSTRAINT IF EXISTS submissions_status_check;
ALTER TABLE submissions
    ADD CONSTRAINT submissions_status_check
    CHECK (status IN ('pending', 'review', 'excluded', 'captured', 'analyzed', 'failed'));

-- Old OCR photo submissions have no confirmed transcript and must be captured again.
UPDATE submissions
SET status = 'pending', ocr_text = NULL, ocr_confidence = NULL, error = NULL
WHERE status IN ('captured', 'failed')
  AND text_source = 'ocr'
  AND ocr_text IS NULL;

COMMIT;
