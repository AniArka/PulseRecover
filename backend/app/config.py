"""Application configuration loaded from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    app_env: str = os.getenv("APP_ENV", "development")
    database_url: str = os.getenv("DATABASE_URL", "sqlite:///./pulserecover.db")
    razorpay_key_id: str = os.getenv("RAZORPAY_KEY_ID", "")
    razorpay_key_secret: str = os.getenv("RAZORPAY_KEY_SECRET", "")
    razorpay_webhook_secret: str = os.getenv("RAZORPAY_WEBHOOK_SECRET", "")
    simulator_api_key: str = os.getenv("SIMULATOR_API_KEY", "dev-simulator-key")
    admin_api_key: str = os.getenv("ADMIN_API_KEY", "dev-admin-key")
    ai_provider: str = os.getenv("AI_PROVIDER", "rules")
    groq_api_key: str = os.getenv("GROQ_API_KEY", "")
    groq_base_url: str = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
    groq_model: str = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
    merchant_id: str = os.getenv("MERCHANT_ID", "merchant_demo_001")
    policy_version: str = "v1.0.0"
    recovery_delay_seconds: int = int(os.getenv("RECOVERY_DELAY_SECONDS", "5"))
    enable_background_worker: bool = os.getenv("ENABLE_BACKGROUND_WORKER", "true").lower() in {
        "1",
        "true",
        "yes",
    }

    @property
    def is_dev(self) -> bool:
        return self.app_env.lower() in {"development", "dev", "test"}

    def validate_startup(self) -> None:
        """Refuse to boot in non-development mode with built-in default credentials."""
        if not self.is_dev:
            if not self.admin_api_key or self.admin_api_key == "dev-admin-key":
                raise RuntimeError("ADMIN_API_KEY must be set to a non-default secret outside development")
            if not self.simulator_api_key or self.simulator_api_key == "dev-simulator-key":
                raise RuntimeError("SIMULATOR_API_KEY must be set to a non-default secret outside development")


def get_settings() -> Settings:
    return Settings()
