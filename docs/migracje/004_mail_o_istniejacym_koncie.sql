-- Nowy rodzaj wpisu w outboxie (account_exists_email). Można uruchamiać wielokrotnie.
BEGIN;
ALTER TABLE outbox DROP CONSTRAINT IF EXISTS outbox_kind;
ALTER TABLE outbox ADD CONSTRAINT outbox_kind CHECK (kind IN (
    'offer', 'cv', 'cv_file', 'company', 'candidate', 'password_reset_email',
    'email_verification', 'account_exists_email', 'application_match'
));
COMMIT;
