from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ALPACA_API_KEY: str
    ALPACA_API_SECRET: str
    ALPACA_TRADING_URL: str = "https://paper-api.alpaca.markets"
    ALPACA_DATA_URL: str = "https://data.alpaca.markets"
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""
    ACCOUNT_SIZE: float = 500.0
    RULES_VERSION: str = "v0"
    UNIVERSE: list[str] = ["SPY", "QQQ", "IWM"]
    DB_PATH: str = "desk.db"
    KILL_SWITCH_RESET: bool = False


@lru_cache
def get_settings() -> Settings:
    return Settings()
