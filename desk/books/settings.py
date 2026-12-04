"""Settings for the books package. Own class so it needs no Alpaca trading keys and never reads
TELEGRAM_BOT_*. Same env-source customisation as desk.config.ChannelSettings."""
from pydantic_settings import BaseSettings, SettingsConfigDict

from desk.config import Settings


class BooksSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    BOOKS_DB_PATH: str = "data/books.db"
    CHANNELS_DB_PATH: str = "data/channels.db"
    FOLLOW_CHANNEL: str = "OptionT1"
    RC_CHANNEL: str = "-1001431432035"  # "" disables
    # Shares TradeWise's Schwab app (one app per individual) but keeps its own token file.
    SCHWAB_APP_KEY: str = ""
    SCHWAB_APP_SECRET: str = ""
    SCHWAB_CALLBACK_URL: str = "https://127.0.0.1"
    SCHWAB_TOKEN_PATH: str = "data/schwab_token.json"
    ALPACA_API_KEY: str = ""
    ALPACA_API_SECRET: str = ""
    ALPACA_DATA_URL: str = "https://data.alpaca.markets"
    QUOTE_POLL_SECONDS: float = 3.0
    SCHWAB_MAX_REQ_PER_MIN: int = 60
    SCREENSHOT_MODEL: str = "claude-opus-5-5"  # desk.books.screenshots vision reader
    SCREENSHOT_DAILY_MAX: int = 200  # model calls per ET day
    # The paper runner's own Telegram bot and private group (spec 6.7); never TELEGRAM_*.
    BOOKS_TELEGRAM_BOT_TOKEN: str = ""
    BOOKS_TELEGRAM_CHAT_ID: str = ""
    # a second group (same bot) for the own books' alerts; "" = everything goes to the main chat
    BOOKS_TELEGRAM_OWN_CHAT_ID: str = ""
    PAPER_RUN_SECONDS: float = 60
    # accounts whose entries, fills, exits and corrections are sent in real time; every other
    # account appears only in the 16:20 scorecard
    PAPER_ALERT_ACCOUNTS: str = "rc_fade/1k,premium/1k,t1_follow/10k,rc_follow/10k"
    ALERTS_LLM_MODEL: str = "claude-haiku-5-5"  # desk.alerts_llm extractor (claude-opus-5-5 to compare)

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        return Settings.settings_customise_sources.__func__(
            cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings)
