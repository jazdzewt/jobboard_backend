from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    debug: bool = False

    database_url: str

    clamav_host: str = "localhost"
    clamav_port: int = 3310
    clamav_timeout: float = 30


settings = Settings()  # pyrefly: ignore[missing-argument]
