from dataclasses import dataclass


@dataclass(frozen=True)
class ProviderConfig:
    key: str                 # "streamly": used in env var names and the DB file name
    display_name: str        # "Streamly": shown on the pages
    color: str               # brand colour for the header
    plans: dict[str, str]    # plan code -> label on the plan page
    partner_api: bool = False  # True = also expose /partner/v1 (no browser, no CAPTCHA)
