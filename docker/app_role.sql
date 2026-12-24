-- Rola, na której aplikacja łączy się z bazą: bez uprawnień superusera.
-- Można uruchamiać wielokrotnie. Nie zmienia danych, tylko rolę, właściciela tabel i hasło.
-- Uruchamia: obraz Postgresa przy pierwszym starcie, a potem scripts/_docker.py (setup_app_role).
\set ON_ERROR_STOP on
\getenv app_user APP_DB_USER
\getenv app_password APP_DB_PASSWORD

BEGIN;

SELECT format('CREATE ROLE %I', :'app_user')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'app_user') \gexec

ALTER ROLE :"app_user" WITH LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- CREATE, bo aplikacja przy starcie tworzy brakujące tabele (create_all).
GRANT USAGE, CREATE ON SCHEMA public TO :"app_user";

-- Tabele założone wcześniej przez superusera. Sekwencje i indeksy zmieniają właściciela razem z nimi.
SELECT format('ALTER TABLE public.%I OWNER TO %I', tablename, :'app_user')
FROM pg_tables
WHERE schemaname = 'public' AND tableowner <> :'app_user' \gexec

COMMIT;
