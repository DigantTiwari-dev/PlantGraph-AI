from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    relate_db_path: str = "./data/plantgraph.rl"
    relate_storage_mode: str = "file"  # "file" (.rl), "directory", or "memory"
    checkpoint_db_path: str = "./data/langgraph_checkpoints.db"
    upload_dir: str = "./data/uploads"
    sample_data_dir: str = "./sample_data"
    api_host: str = "0.0.0.0"
    api_port: int = 8000
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    jwt_secret_key: str = "plantgraph-dev-secret-change-in-production-32bytes"
    jwt_algorithm: str = "HS256"
    jwt_expire_minutes: int = 1440

    llm_provider: str = "gemini"  # "gemini" (default) | "openai"
    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = "gpt-4o-mini"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"

    # Scalable batch upload & background processing configuration
    batch_upload_chunk_size: int = 25
    batch_max_concurrent_uploads: int = 3
    batch_worker_count: int = 2
    batch_max_inflight_queue: int = 1000
    batch_processing_timeout_seconds: int = 120
    batch_max_retries: int = 3
    batch_stale_upload_hours: int = 24

    # Optional P&ID OCR settings
    enable_ocr: bool = True
    tesseract_cmd: str = ""
    ocr_min_chars_per_page: int = 25
    ocr_dpi: int = 200

    def resolve_path(self, raw_path: str) -> Path:
        path = Path(raw_path)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path.resolve()

    @property
    def db_file(self) -> Path:
        return self.resolve_path(self.relate_db_path)

    @property
    def checkpoint_file(self) -> Path:
        return self.resolve_path(self.checkpoint_db_path)

    @property
    def uploads_path(self) -> Path:
        return self.resolve_path(self.upload_dir)

    @property
    def sample_data_path(self) -> Path:
        return self.resolve_path(self.sample_data_dir)

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


settings = Settings()
