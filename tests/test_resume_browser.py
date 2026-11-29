from datetime import datetime, timedelta, timezone

import pytest

from app.config import Settings
from app.models import ResumePromotion
from app.services import resume_browser


def test_default_browser_check_is_eight_hours():
    settings = Settings(_env_file=None)
    assert settings.hh_resume_check_interval_minutes == 480
    assert settings.hh_resume_raise_interval_hours == 24


def test_next_raise_is_24_hours_after_success():
    moment = datetime(2026, 11, 29, 11, 29, tzinfo=timezone.utc)
    row = ResumePromotion(resume_id="r1", title="Директор ИТ", last_success_at=moment)
    assert resume_browser.next_raise_at(row, 24) == moment + timedelta(hours=24)


def test_raise_button_accepts_non_breaking_space():
    card = resume_browser.BrowserResume(
        resume_id="r1",
        title="Директор ИТ",
        url=None,
        action_text="Поднять в\u00a0поиске",
        card_index=0,
    )
    assert card.can_raise is True


@pytest.mark.asyncio
async def test_code_is_read_through_personal_assistant(monkeypatch):
    class Response:
        status_code = 200

        def json(self):
            return {
                "result": {
                    "isError": False,
                    "content": [{"type": "text", "text": '{"status":"found","code":"1234"}'}],
                }
            }

    class Client:
        def __init__(self, **_kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def post(self, url, headers, json):
            assert url == "http://assistant/mcp"
            assert headers["Authorization"].startswith("Bearer ")
            assert json["params"]["name"] == "hh_login_code"
            assert json["params"]["arguments"]["email"] == "Alek_s@mail.ru"
            return Response()

    monkeypatch.setattr(resume_browser.httpx, "AsyncClient", Client)
    settings = Settings(
        _env_file=None,
        personal_assistant_mcp_url="http://assistant/mcp",
        personal_assistant_mcp_key="secret-from-env",
        hh_login_email="Alek_s@mail.ru",
    )
    code = await resume_browser.request_hh_code(
        settings, datetime(2026, 11, 29, tzinfo=timezone.utc)
    )
    assert code == "1234"


def test_resume_checkbox_api(client, db):
    row = ResumePromotion(resume_id="r1", title="Директор ИТ", available=True)
    db.add(row)
    db.commit()

    response = client.patch("/api/resumes/r1", json={"auto_raise": True})

    assert response.status_code == 200
    assert response.json()["auto_raise"] is True


def test_resume_page_contains_checkbox(client, db):
    db.add(ResumePromotion(resume_id="r2", title="Директор ИТ", available=True))
    db.commit()

    response = client.get("/resumes")

    assert response.status_code == 200
    assert "Директор ИТ" in response.text
    assert "resume-auto-toggle" in response.text
