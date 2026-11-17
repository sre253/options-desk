from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import (BaseSettings, DotEnvSettingsSource, EnvSettingsSource,
                               SettingsConfigDict)


def _plain_list_ok(cls):
    """Let UNIVERSE be a plain comma-separated string (systemd's EnvironmentFile strips quotes,
    so JSON lists break there). JSON lists still work; the validator normalises either form."""
    class Source(cls):
        def decode_complex_value(self, field_name, field, value):
            try:
                return super().decode_complex_value(field_name, field, value)
            except ValueError:  # JSONDecodeError / SettingsError are ValueErrors
                if field_name == "UNIVERSE" and isinstance(value, str):
                    return value
                raise
    return Source


_EnvSource = _plain_list_ok(EnvSettingsSource)
_DotEnvSource = _plain_list_ok(DotEnvSettingsSource)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    ALPACA_API_KEY: str
    ALPACA_API_SECRET: str
    ALPACA_TRADING_URL: str = "https://paper-api.alpaca.markets"
    ALPACA_DATA_URL: str = "https://data.alpaca.markets"
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""
    ACCOUNT_SIZE: float = 25000.0  # v0.2: notional book the % limits size against
    RULES_VERSION: str = "v0.2"
    UNIVERSE: list[str] = ["SPY", "QQQ", "IWM", "DIA", "GLD", "TLT", "XLF", "AAPL", "MSFT",
                           "NVDA", "AMZN", "META", "GOOGL", "TSLA", "AMD", "AVGO", "NFLX",
                           "PLTR", "COIN", "MSTR"]
    # symbol,date CSV (scripts/fetch_earnings.py). Used only to tag earnings plays; missing = no tags.
    EARNINGS_CSV: str = "data/earnings.csv"
    DB_PATH: str = "desk.db"
    KILL_SWITCH_RESET: bool = False

    @field_validator("UNIVERSE", mode="before")
    @classmethod
    def _split_universe(cls, v):
        if isinstance(v, str):
            v = v.split(",")
        out = [str(x).strip().upper() for x in v if str(x).strip()]
        if not out:
            raise ValueError("UNIVERSE must list at least one symbol")
        return out

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        return (init_settings, _EnvSource(settings_cls),
                _DotEnvSource(settings_cls, env_file=dotenv_settings.env_file,
                              env_file_encoding=dotenv_settings.env_file_encoding),
                file_secret_settings)


@lru_cache
def get_settings() -> Settings:
    return Settings()
