import os
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).lower() in {"1", "true", "yes", "on"}


def load_env_file() -> None:
    env_path = Path(__file__).resolve().parents[1] / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env_file()


@dataclass(frozen=True)
class Settings:
    admin_username: str = os.getenv("ADMIN_USERNAME", "")
    admin_password: str = os.getenv("ADMIN_PASSWORD", "")
    database_path: str = os.getenv("DATABASE_PATH", "data/experiment.db")
    simulation_database_path: str = os.getenv("SIMULATION_DATABASE_PATH", "data/simulation.db")
    export_data_path: str = os.getenv("EXPORT_DATA_PATH", str(PROJECT_ROOT / "data"))
    openai_api_key: str = os.getenv("OPENAI_API_KEY", "")
    openai_base_url: str = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1")
    openai_model: str = os.getenv("OPENAI_MODEL", "gpt-5.4-mini-2026-03-17")
    openai_reasoning_effort: str = os.getenv("OPENAI_REASONING_EFFORT", "low")
    ai_max_output_tokens: int = int(os.getenv("AI_MAX_OUTPUT_TOKENS", "4096"))
    ai_sentence_delay_seconds: float = float(os.getenv("AI_SENTENCE_DELAY_SECONDS", "0.8"))
    muca_debounce_seconds: float = float(os.getenv("MUCA_DEBOUNCE_SECONDS", "0.5"))
    discussion_duration_seconds: int = int(os.getenv("DISCUSSION_DURATION_SECONDS", "900"))
    moderator_opening_delay_seconds: float = float(os.getenv("MODERATOR_OPENING_DELAY_SECONDS", "5"))
    ai_opening_delay_seconds: float = float(os.getenv("AI_OPENING_DELAY_SECONDS", "3"))
    live_web_search_timeout_seconds: float = float(os.getenv("LIVE_WEB_SEARCH_TIMEOUT_SECONDS", "20"))
    live_web_search_retry_delay_seconds: float = float(
        os.getenv("LIVE_WEB_SEARCH_RETRY_DELAY_SECONDS", "1")
    )
    topic_brief_search_timeout_seconds: float = float(
        os.getenv("TOPIC_BRIEF_SEARCH_TIMEOUT_SECONDS", "90")
    )
    # MUCA-style pacing (no total cap): warm up before C first speaks, cool down each
    # intervention type before it can repeat, and keep a global gap between responses.
    muca_warmup_messages: int = int(os.getenv("MUCA_WARMUP_MESSAGES", "2"))
    muca_cooldown_messages: int = int(os.getenv("MUCA_COOLDOWN_MESSAGES", "3"))
    muca_min_gap_messages: int = int(os.getenv("MUCA_MIN_GAP_MESSAGES", "0"))
    frontend_origin: str = os.getenv("FRONTEND_ORIGIN", "http://localhost:5173")
    cookie_secure: bool = env_bool("COOKIE_SECURE")
    admin_session_seconds: int = int(os.getenv("ADMIN_SESSION_SECONDS", str(8 * 60 * 60)))
    participant_session_seconds: int = int(os.getenv("PARTICIPANT_SESSION_SECONDS", str(24 * 60 * 60)))
    admin_login_attempts: int = int(os.getenv("ADMIN_LOGIN_ATTEMPTS", "5"))
    admin_login_window_seconds: int = int(os.getenv("ADMIN_LOGIN_WINDOW_SECONDS", "300"))

    def ensure_directories(self) -> None:
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.simulation_database_path).parent.mkdir(parents=True, exist_ok=True)
        Path(self.export_data_path).mkdir(parents=True, exist_ok=True)

    def validate(self) -> None:
        if not self.openai_api_key:
            raise RuntimeError(
                "OPENAI_API_KEY is required. Run configure-openai.ps1 before starting the app."
            )
        if not self.admin_username or not self.admin_password:
            raise RuntimeError("ADMIN_USERNAME and ADMIN_PASSWORD are required.")
        if self.admin_username == "admin" and self.admin_password == "admin":
            raise RuntimeError(
                "Default admin/admin credentials are not allowed. Run configure-openai.ps1."
            )


settings = Settings()
