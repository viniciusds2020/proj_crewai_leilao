import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()
os.environ.setdefault("CREWAI_DISABLE_TELEMETRY", "true")
os.environ.setdefault("OTEL_SDK_DISABLED", "true")
ROOT = Path(__file__).resolve().parents[2]
DATA = Path(os.getenv("DATA_DIR", "data"))
CONFIG = Path(os.getenv("CONFIG_DIR", ROOT / "config"))
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
