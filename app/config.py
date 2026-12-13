"""Central configuration, loaded from environment variables (.env supported)."""
import os
import unicodedata
from pathlib import Path

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:  # python-dotenv is optional
    pass


def _clean(name: str, default: str = "") -> str:
    """Read an env var and strip whitespace plus invisible Unicode format characters
    (e.g. U+2069) that often sneak in when copying values from web pages."""
    value = os.getenv(name, default)
    return "".join(ch for ch in value if unicodedata.category(ch) != "Cf").strip()


class Settings:
    # --- WhatsApp Cloud API (Meta) ---
    WA_TOKEN = _clean("WA_TOKEN")                           # permanent system-user token
    WA_PHONE_NUMBER_ID = _clean("WA_PHONE_NUMBER_ID")
    WA_VERIFY_TOKEN = os.getenv("WA_VERIFY_TOKEN", "change-me")
    WA_APP_SECRET = _clean("WA_APP_SECRET")                 # used to verify webhook signatures
    WA_API_VERSION = os.getenv("WA_API_VERSION", "v20.0")

    # Approved template used to deliver the PDF to the patient
    # (needed because the patient usually hasn't messaged the bot in the last 24h).
    # Template must have a DOCUMENT header and a body with 2 variables: {{1}} patient name, {{2}} doctor name.
    WA_TEMPLATE_NAME = os.getenv("WA_TEMPLATE_NAME", "prescription_ready")
    WA_TEMPLATE_LANG = os.getenv("WA_TEMPLATE_LANG", "en")
    # "direct" = send the PDF as a normal document (works when the patient messaged the bot in the last 24h;
    #            easiest for demos, no template approval needed)
    # "template" = use the approved template above (production), falls back to direct if it fails
    PATIENT_SEND_MODE = os.getenv("PATIENT_SEND_MODE", "direct")

    # Only these numbers may use the doctor features (comma-separated, international format, no '+')
    ALLOWED_DOCTORS = {p.strip() for p in _clean("ALLOWED_DOCTORS").split(",") if p.strip()}

    # --- AI ---
    # Any OpenAI-compatible provider. Defaults to Groq's FREE tier (console.groq.com).
    # For OpenAI instead: AI_BASE_URL=https://api.openai.com/v1, TRANSCRIBE_MODEL=gpt-4o-transcribe, EXTRACT_MODEL=gpt-4o
    AI_API_KEY = _clean("AI_API_KEY") or _clean("OPENAI_API_KEY")
    AI_BASE_URL = os.getenv("AI_BASE_URL", "https://api.groq.com/openai/v1")
    TRANSCRIBE_MODEL = os.getenv("TRANSCRIBE_MODEL", "whisper-large-v3")
    EXTRACT_MODEL = os.getenv("EXTRACT_MODEL", "llama-3.3-70b-versatile")

    # --- Storage ---
    DATA_DIR = Path(os.getenv("DATA_DIR", "./data"))
    DB_PATH = DATA_DIR / "rxbot.sqlite3"
    DELETE_AUDIO_AFTER_TRANSCRIBE = os.getenv("DELETE_AUDIO_AFTER_TRANSCRIBE", "true").lower() == "true"

    # --- PDF layout: how much of the letterhead image is reserved for header/footer artwork ---
    # Detect pre-printed fields / body area on the letterhead automatically (falls back to the fractions below)
    LETTERHEAD_AUTODETECT = os.getenv("LETTERHEAD_AUTODETECT", "true").lower() == "true"
    HEADER_FRACTION = float(os.getenv("HEADER_FRACTION", "0.18"))  # top 18% of page
    FOOTER_FRACTION = float(os.getenv("FOOTER_FRACTION", "0.07"))  # bottom 7% of page


settings = Settings()
for sub in ("audio", "assets", "pdf"):
    (settings.DATA_DIR / sub).mkdir(parents=True, exist_ok=True)
