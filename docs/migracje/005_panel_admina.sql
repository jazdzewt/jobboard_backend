-- Zatwierdzanie firm przez admina i mail o decyzji. Można uruchamiać wielokrotnie.
-- Tabelę admin_actions tworzy sama aplikacja przy starcie.
BEGIN;

-- Firmy, które już są w bazie, zostają zatwierdzone, żeby ich oferty nie zniknęły.
-- Nowe czekają na decyzję (zmiana wartości domyślnej niżej).
ALTER TABLE companies
    ADD COLUMN IF NOT EXISTS approval_status VARCHAR(32) NOT NULL DEFAULT 'approved',
    ADD COLUMN IF NOT EXISTS approval_decided_at TIMESTAMPTZ,
    ADD COLUMN IF NOT EXISTS rejection_reason TEXT;
ALTER TABLE companies ALTER COLUMN approval_status SET DEFAULT 'pending';
ALTER TABLE companies DROP CONSTRAINT IF EXISTS company_approval_status;
ALTER TABLE companies ADD CONSTRAINT company_approval_status
    CHECK (approval_status IN ('pending', 'approved', 'rejected'));

ALTER TABLE outbox DROP CONSTRAINT IF EXISTS outbox_kind;
ALTER TABLE outbox ADD CONSTRAINT outbox_kind CHECK (kind IN (
    'offer', 'cv', 'cv_file', 'company', 'candidate', 'password_reset_email',
    'email_verification', 'account_exists_email', 'company_decision_email', 'application_match'
));

COMMIT;
