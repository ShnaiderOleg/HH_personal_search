from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # hh.ru
    hh_base_url: str = "https://hh.ru"
    hh_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
    )
    hh_session_cookies: str = ""

    # Автоподнятие резюме через отдельный Chromium на сервере.
    hh_resume_automation_enabled: bool = False
    hh_login_email: str = ""
    hh_resumes_url: str = "https://hh.ru/applicant/profile/me"
    hh_browser_profile_dir: Path = BASE_DIR / "data" / "hh-browser-profile"
    hh_browser_executable_path: str = ""
    hh_browser_headless: bool = True
    hh_browser_timeout_seconds: int = 45
    hh_resume_check_interval_minutes: int = 480
    hh_resume_raise_interval_hours: int = 24
    hh_resume_action_delay_seconds: int = 3
    hh_login_code_timeout_seconds: int = 120
    hh_login_code_poll_seconds: int = 5

    # Узкий MCP-ключ PersonalAssistant роли resume; секрет хранится только в .env.
    personal_assistant_mcp_url: str = "http://127.0.0.1:18080/mcp"
    personal_assistant_mcp_key: str = ""

    # scraping / polling
    poll_interval_minutes: int = 120
    request_delay_seconds: float = 3.0
    max_pages: int = 3
    scrape_timeout_seconds: float = 30.0

    # telegram
    tg_bot_token: str = ""
    tg_chat_ids: str = ""

    # email
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    email_from: str = ""
    email_to: str = ""

    # db
    db_path: Path = BASE_DIR / "data" / "hh.db"

    # отображение времени (IANA, например Europe/Moscow)
    app_timezone: str = "Europe/Moscow"

    # начальная дата временного ряда на дашборде
    dashboard_stats_from: date = date(2026, 8, 18)

    # версия URL статических файлов; пусто = хеш содержимого CSS/JS
    static_version: str = ""

    # нейросетевая оценка соответствия резюме
    gigachat_auth_key: str = ""
    proxyapi_api_key: str = ""
    proxyapi_base_url: str = "https://openai.api.proxyapi.ru/v1"
    ollama_base_url: str = "http://localhost:11434"
    ai_request_delay_seconds: float = 1.0

    @property
    def tg_chat_id_list(self) -> list[int]:
        return [int(x.strip()) for x in self.tg_chat_ids.split(",") if x.strip()]

    @property
    def cookie_header(self) -> str:
        return self.hh_session_cookies.strip()


@lru_cache
def get_settings() -> Settings:
    return Settings()
