-- Capture review (#366): who resolved a pending Capture from review. The uploader stays in
-- uploaded_by / uploaded_via; a Bill posted unattended has no reviewer.

ALTER TABLE captures ADD COLUMN IF NOT EXISTS reviewed_by  TEXT;
ALTER TABLE captures ADD COLUMN IF NOT EXISTS reviewed_via TEXT;

INSERT INTO schema_migrations (version) VALUES ('041_capture_review')
ON CONFLICT DO NOTHING;
