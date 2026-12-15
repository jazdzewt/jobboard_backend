-- Potwierdzanie adresu e-mail. Uruchomic raz na istniejacej bazie, po 001_reset_hasla.sql
-- i przed startem nowej wersji API (zob. docs/uruchomienie.md). Nowa, pusta baza tego
-- nie potrzebuje. Mozna powtorzyc, ale nie uruchamiac potem ponownie 001.
-- Bez polskich znakow, bo PowerShell 5.1 psuje je przy przekazywaniu pliku do psql.

BEGIN;

DO $$
BEGIN
    IF to_regclass('users') IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'users' AND column_name = 'email_verified_at'
    ) THEN
        ALTER TABLE users ADD COLUMN email_verified_at TIMESTAMP WITH TIME ZONE;
        -- Konta sprzed tej zmiany uznajemy za potwierdzone, zeby nikogo nie zablokowac.
        -- Tylko przy dodawaniu kolumny, wiec powtorka nie potwierdzi nowych kont.
        UPDATE users SET email_verified_at = now();
    END IF;
END
$$;

ALTER TABLE IF EXISTS outbox DROP CONSTRAINT IF EXISTS outbox_kind;
ALTER TABLE IF EXISTS outbox ADD CONSTRAINT outbox_kind CHECK (
    kind IN (
        'offer', 'cv', 'cv_file', 'company', 'candidate',
        'password_reset_email', 'email_verification'
    )
);

COMMIT;
