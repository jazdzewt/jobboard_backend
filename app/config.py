from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

RESOURCES_DIR = Path(__file__).resolve().parent / "resources"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Szczegóły błędów w odpowiedziach i logowanie zapytań SQL (z danymi). Nie włączać na produkcji.
    debug: bool = False
    # Swagger (/docs, /redoc) i /openapi.json. Domyślnie wyłączone, włączać tylko lokalnie.
    api_docs: bool = False

    database_url: str

    clamav_host: str = "localhost"
    clamav_port: int = 3310
    clamav_timeout: float = 30

    # Magazyn plików SeaweedFS przez API zgodne z S3 (zob. app.clients.storage).
    s3_endpoint_url: str = "http://localhost:8333"
    s3_region: str = "us-east-1"
    s3_bucket: str = "jobboard-files"
    s3_timeout: float = 10
    # Klucze dostępu ustawiane w kontenerze SeaweedFS (docker-compose.yml) z tych samych zmiennych.
    s3_access_key: SecretStr
    s3_secret_key: SecretStr

    # Moduł AI (repozytorium jobboard, zob. app.clients.ai_module). Też domyślnie startuje
    # na porcie 8000, więc jeden z nich trzeba uruchomić na innym porcie.
    ai_base_url: str = "http://localhost:8001"
    # Wspólny sekret z modułem AI, wysyłany w nagłówku X-Internal-Api-Key.
    ai_api_key: SecretStr = Field(min_length=32)
    # Odczyt jest długi, bo przetwarzanie CV czeka na LLM.
    ai_timeout: float = 120
    ai_connect_timeout: float = 5

    redis_url: str
    redis_timeout: float = 1

    # Klucz HMAC, którym hashowane są adresy IP w kluczach limitera w Redisie.
    # Musi być taki sam we wszystkich instancjach, żeby liczyły wspólny limit.
    rate_limit_secret: SecretStr = Field(min_length=32)

    # Klucz podpisujący tokeny JWT. Jego zmiana unieważnia wszystkie wydane tokeny.
    # Krótki dałoby się odgadnąć na podstawie dowolnego tokenu i podrabiać logowanie.
    jwt_secret: SecretStr = Field(min_length=32)

    # Poczta przez SMTP (zob. app.clients.mail). Domyślnie Mailpit z docker-compose.yml.
    mail_server: str = "localhost"
    mail_port: int = 1025
    mail_username: str | None = None
    mail_password: SecretStr | None = None
    # none: bez szyfrowania (tylko Mailpit), starttls: zwykle port 587, tls: zwykle 465.
    mail_security: Literal["none", "starttls", "tls"] = "none"
    mail_from: str = "JobBoard <noreply@jobboard.local>"
    mail_timeout: float = 10

    # Adres frontendu: do linków w mailach i jedyny dozwolony w CORS.
    frontend_url: str = "http://localhost:3000"

    # Zakazane słowa (jedno w linii), wczytywane raz przy starcie aplikacji.
    blacklist_file: Path = RESOURCES_DIR / "blacklist.txt"

    # Lista miast w Polsce (nazwa;województwo;ludność), wczytywana raz przy pierwszym użyciu.
    cities_file: Path = RESOURCES_DIR / "cities_pl.txt"


settings = Settings()
