-- Wynik dopasowania zapisywany w aplikacji. Uruchomic raz na istniejacej bazie, przed
-- startem nowej wersji API (zob. docs/uruchomienie.md). Nowa, pusta baza tego nie
-- potrzebuje. Mozna powtorzyc.
-- Bez polskich znakow, bo PowerShell 5.1 psuje je przy przekazywaniu pliku do psql.

BEGIN;

ALTER TABLE IF EXISTS applications ADD COLUMN IF NOT EXISTS match_details JSONB;

ALTER TABLE IF EXISTS outbox DROP CONSTRAINT IF EXISTS outbox_kind;
ALTER TABLE IF EXISTS outbox ADD CONSTRAINT outbox_kind CHECK (
    kind IN (
        'offer', 'cv', 'cv_file', 'company', 'candidate',
        'password_reset_email', 'email_verification', 'application_match'
    )
);

COMMIT;
