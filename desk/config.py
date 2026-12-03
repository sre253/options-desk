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
                if field_name in _PLAIN_LISTS and isinstance(value, str):
                    return value
                raise
    return Source


_PLAIN_LISTS = {"UNIVERSE", "TELEGRAM_CHANNELS"}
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


class ChannelSettings(BaseSettings):
    """Telegram channel reader (python -m desk.channels). Separate from Settings so reading
    channels needs no Alpaca keys. Same Telethon user-account login as TradeWise's gap analyzer:
    API id/hash from my.telegram.org, channels as usernames or numeric ids."""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    TELEGRAM_API_ID: int = 0
    TELEGRAM_API_HASH: str = ""
    TELEGRAM_CHANNELS: list[str] = []
    # Telethon adds ".session". Its own login: never copy TradeWise's session file, since
    # one auth key used from two places at once gets revoked by Telegram.
    TELEGRAM_SESSION: str = "data/telegram"
    CHANNELS_DB_PATH: str = "data/channels.db"
    # Photos (screenshots) from these channels are saved for later reading; the comma list is
    # matched against the stored channel value.
    MEDIA_CHANNELS: str = "OptionT1,-1001431432035"
    MEDIA_DIR: str = "data/media"
    MEDIA_MAX_BYTES: int = 5_000_000

    @field_validator("TELEGRAM_CHANNELS", mode="before")
    @classmethod
    def _split_channels(cls, v):
        if isinstance(v, str):
            v = v.split(",")
        return [str(x).strip() for x in v if str(x).strip()]

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        return Settings.settings_customise_sources.__func__(
            cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings)


@lru_cache
def get_settings() -> Settings:
    return Settings()
