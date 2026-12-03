import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parents[2]
PROJECT_ROOT = BASE_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from shared.config import load_config, to_bool

DISCORD_AUTH_URL = "https://discord.com/api/oauth2/authorize"
DISCORD_TOKEN_URL = "https://discord.com/api/oauth2/token"
DISCORD_USER_URL = "https://discord.com/api/users/@me"


def _load_config() -> dict[str, str]:
    keys = {
        "DISCORD_CLIENT_ID": "",
        "DISCORD_CLIENT_SECRET": "",
        "DISCORD_REDIRECT_URI": "",
        "FLASK_SECRET_KEY": "",
        "FLASK_DEBUG": "false",
        "DEV": "false",
        "PERFORMANCE_METRICS_ENABLED": "true",
        "PERFORMANCE_REQUEST_SAMPLE_RATE": "0.10",
        "PERFORMANCE_SLOW_REQUEST_MS": "750",
    }
    return load_config(keys, PROJECT_ROOT)


CONFIG = _load_config()

DISCORD_CLIENT_ID = CONFIG["DISCORD_CLIENT_ID"]
DISCORD_CLIENT_SECRET = CONFIG["DISCORD_CLIENT_SECRET"]
DISCORD_REDIRECT_URI = CONFIG["DISCORD_REDIRECT_URI"]
FLASK_SECRET_KEY = CONFIG["FLASK_SECRET_KEY"]
FLASK_DEBUG = to_bool(CONFIG["FLASK_DEBUG"])
DEV = to_bool(CONFIG["DEV"])
PERFORMANCE_METRICS_ENABLED = to_bool(CONFIG["PERFORMANCE_METRICS_ENABLED"])
PERFORMANCE_REQUEST_SAMPLE_RATE = CONFIG["PERFORMANCE_REQUEST_SAMPLE_RATE"]
PERFORMANCE_SLOW_REQUEST_MS = CONFIG["PERFORMANCE_SLOW_REQUEST_MS"]
if not FLASK_SECRET_KEY:
    raise RuntimeError("FLASK_SECRET_KEY is missing")
