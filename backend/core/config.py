from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "Local AI Personal Assistant"
    environment: str = "development"
    database_url: str = "sqlite:///./assistant.db"
    ollama_url: str = "http://127.0.0.1:11434"
    model: str = "qwen3.5:4b"
    # Coding requests go to a model trained for code (see services/routing.py).
    # Empty string turns coding mode off and everything uses `model`.
    coder_model: str = "qwen2.5-coder:7b"
    # Tokens the model can see at once (prompt + reply). Ollama's small default
    # cut long answers off; whole programs need the bigger coding window.
    context_tokens: int = 8192
    coder_context_tokens: int = 16384
    # "Build me a game/app" requests and auto-fix rounds use a bigger, slower coder that
    # makes fewer mistakes. Empty string turns it off (the coder_model is used instead).
    big_coder_model: str = "qwen2.5-coder:14b"
    big_coder_context_tokens: int = 16384
    # Local Ollama model that turns text into vectors for file search.
    embedding_model: str = "nomic-embed-text"
    # Let the model look things up online (Wikipedia, DuckDuckGo Instant Answers, Open-Meteo
    # weather). Free and keyless; only the query leaves the computer. False removes the tools.
    web_lookups_enabled: bool = True
    # Everyday (non-coding) questions: search the web and open a result before answering.
    web_search_first: bool = True
    # Dictation runs on this computer with faster-whisper (optional package). The model
    # folder is downloaded once; transcription never goes online. Empty turns it off.
    whisper_model_dir: str = "models/whisper-base"
    # Encrypted backups (python -m backend.backup). Point backup_dir at another drive or
    # a USB stick so a disk failure doesn't take the backups too. 0 hours: manual only.
    backup_dir: str = "backups"
    backup_every_hours: int = 24
    backup_keep: int = 14
    allowed_origins: str = "http://localhost:5173"
    max_context_messages: int = 20
    workspace_dir: Path = Path("assistant_workspace")
    max_file_bytes: int = 1_000_000
    api_key: str | None = None
    auth_required: bool = True
    session_hours: int = 12
    secure_cookies: bool = False
    security_dir: Path = Path(".security")
    master_key: str | None = None
    opa_url: str = "http://127.0.0.1:8181"
    opa_required: bool = False
    openshell_enabled: bool = False
    # Approvals nobody decides on expire, so an old request can't be approved by surprise later.
    approval_pending_hours: int = 24
    # The 30-second loop that runs automations and fires reminders. Tests turn it
    # off and call the scheduler functions directly, so nothing races with them.
    scheduler_enabled: bool = True

    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="ASSISTANT_", extra="ignore"
    )

    @property
    def origins(self) -> list[str]:
        return [item.strip() for item in self.allowed_origins.split(",") if item.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
