import asyncio
import json
import logging
import os
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from ..config import Settings
from ..db import SessionLocal
from ..models import ResumePromotion, utcnow

logger = logging.getLogger(__name__)

RAISE_TEXT = "Поднять в поиске"
RAISE_ENDPOINT_PART = "/profile/shared/resume/touch"


def normalize_action_text(value: str) -> str:
    """Схлопывает обычные и неразрывные пробелы из текста кнопок hh.ru."""
    return " ".join(value.split())


class ResumeBrowserError(RuntimeError):
    pass


class ResumeAuthRequired(ResumeBrowserError):
    pass


@dataclass(frozen=True)
class BrowserResume:
    resume_id: str
    title: str
    url: str | None
    action_text: str
    card_index: int

    @property
    def can_raise(self) -> bool:
        return normalize_action_text(self.action_text) == RAISE_TEXT


def next_raise_at(row: ResumePromotion, interval_hours: int) -> datetime | None:
    if row.last_success_at is None:
        return None
    value = row.last_success_at
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value + timedelta(hours=interval_hours)


async def request_hh_code(settings: Settings, since: datetime) -> str | None:
    """Получает только код hh.ru через узкий MCP-метод PersonalAssistant."""
    if not settings.personal_assistant_mcp_url or not settings.personal_assistant_mcp_key:
        raise ResumeAuthRequired("Не настроен MCP-доступ к PersonalAssistant")
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "hh_login_code",
            "arguments": {
                "after": since.astimezone(timezone.utc).isoformat(),
                "email": settings.hh_login_email,
            },
        },
    }
    headers = {"Authorization": f"Bearer {settings.personal_assistant_mcp_key}"}
    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.post(
            settings.personal_assistant_mcp_url, headers=headers, json=payload
        )
    if response.status_code != 200:
        raise ResumeAuthRequired(
            f"PersonalAssistant вернул HTTP {response.status_code} при чтении кода"
        )
    body = response.json()
    result = body.get("result") or {}
    if result.get("isError"):
        raise ResumeAuthRequired("PersonalAssistant не смог прочитать код hh.ru")
    content = result.get("content") or []
    if not content:
        return None
    data = json.loads(content[0].get("text") or "{}")
    return str(data["code"]) if data.get("status") == "found" else None


async def wait_for_hh_code(settings: Settings, since: datetime) -> str:
    deadline = asyncio.get_running_loop().time() + settings.hh_login_code_timeout_seconds
    while asyncio.get_running_loop().time() < deadline:
        code = await request_hh_code(settings, since)
        if code:
            return code
        await asyncio.sleep(settings.hh_login_code_poll_seconds)
    raise ResumeAuthRequired("Код входа hh.ru не найден за отведённое время")


class ResumeBrowserManager:
    def __init__(self, settings: Settings):
        self.settings = settings
        self._scheduler: AsyncIOScheduler | None = None
        self._lock = asyncio.Lock()
        self._running = False
        self.last_run_at: datetime | None = None
        self.last_error: str | None = None
        self.auth_state = "disabled" if not settings.hh_resume_automation_enabled else "unknown"

    def start(self) -> None:
        if not self.settings.hh_resume_automation_enabled:
            return
        self._scheduler = AsyncIOScheduler()
        self._scheduler.add_job(
            self.run_due,
            "interval",
            minutes=self.settings.hh_resume_check_interval_minutes,
            id="hh_resume_raise",
            max_instances=1,
        )
        self._scheduler.start()
        asyncio.get_running_loop().create_task(self.run_due())

    def shutdown(self) -> None:
        if self._scheduler:
            self._scheduler.shutdown(wait=False)

    def status(self) -> dict:
        return {
            "enabled": self.settings.hh_resume_automation_enabled,
            "auth_state": self.auth_state,
            "last_run_at": self.last_run_at,
            "last_error": self.last_error,
        }

    async def sync_resumes(self) -> int:
        async with self._lock:
            result = await self._run_browser(sync_only=True)
            return result["found"]

    async def run_due(self) -> dict:
        if not self.settings.hh_resume_automation_enabled:
            return {"checked": 0, "raised": 0, "disabled": True}
        if self._running:
            return {"checked": 0, "raised": 0, "already_running": True}
        async with self._lock:
            self._running = True
            try:
                return await self._run_browser(sync_only=False)
            finally:
                self._running = False

    async def _run_browser(self, sync_only: bool) -> dict:
        playwright = None
        context = None
        self.last_run_at = utcnow()
        try:
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise ResumeBrowserError(
                    "Playwright не установлен; выполните pip install -r requirements.txt"
                ) from exc

            self.settings.hh_browser_profile_dir.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(self.settings.hh_browser_profile_dir, 0o700)
            playwright = await async_playwright().start()
            launch_args = {
                "user_data_dir": str(self.settings.hh_browser_profile_dir),
                "headless": self.settings.hh_browser_headless,
                "locale": "ru-RU",
                "timezone_id": self.settings.app_timezone,
            }
            if self.settings.hh_browser_executable_path:
                launch_args["executable_path"] = self.settings.hh_browser_executable_path
            context = await playwright.chromium.launch_persistent_context(**launch_args)
            page = context.pages[0] if context.pages else await context.new_page()
            await page.goto(
                self.settings.hh_resumes_url,
                wait_until="domcontentloaded",
                timeout=self.settings.hh_browser_timeout_seconds * 1000,
            )
            await self._ensure_authenticated(page)
            await self._dismiss_overlays(page)
            cards = await self._read_cards(page)
            self._save_cards(cards)
            self.auth_state = "authenticated"
            raised = 0 if sync_only else await self._raise_due(page, cards)
            self.last_error = None
            return {"checked": self._selected_count(), "raised": raised, "found": len(cards)}
        except ResumeAuthRequired as exc:
            self.auth_state = "required"
            self.last_error = str(exc)
            logger.warning("hh.ru authorization required: %s", exc)
            return {"checked": 0, "raised": 0, "found": 0, "error": str(exc)}
        except Exception as exc:
            self.last_error = f"{type(exc).__name__}: {exc}"
            logger.exception("resume browser cycle failed")
            return {"checked": 0, "raised": 0, "found": 0, "error": str(exc)}
        finally:
            if context is not None:
                await context.close()
            if playwright is not None:
                await playwright.stop()

    def _selected_count(self) -> int:
        db = SessionLocal()
        try:
            return db.query(ResumePromotion).filter(ResumePromotion.auto_raise.is_(True)).count()
        finally:
            db.close()

    async def _ensure_authenticated(self, page) -> None:
        if not await self._is_login_page(page):
            return
        if not self.settings.hh_login_email:
            raise ResumeAuthRequired("Сессия hh.ru истекла, HH_LOGIN_EMAIL не настроен")

        started = datetime.now(timezone.utc)
        change_email = page.get_by_role("button", name="Изменить почту", exact=True)
        if await change_email.is_visible():
            await change_email.click()
            await page.wait_for_timeout(500)
        login_input = page.locator('input[type="email"], input[type="text"]').first
        if not await login_input.is_visible():
            enter = page.get_by_role("button", name="Войти", exact=True)
            if await enter.is_visible():
                await enter.click()
            mail_radio = page.get_by_role("radio", name="Почта", exact=True)
            await mail_radio.wait_for(state="visible", timeout=15000)
            # В текущей вёрстке hh.ru сам input перекрыт видимым span сегмента.
            # Радиокнопка уже найдена по роли и подписи, поэтому меняем состояние
            # напрямую, не ожидая обычной проверки pointer-events.
            await mail_radio.check(force=True)
            login_input = page.locator('input[type="email"], input[type="text"]').first
        await login_input.wait_for(state="visible", timeout=15000)
        await login_input.fill(self.settings.hh_login_email)
        await page.get_by_role("button", name="Дальше", exact=True).click()

        code_input = page.get_by_role("textbox")
        await code_input.wait_for(state="visible", timeout=20000)
        await code_input.fill(await wait_for_hh_code(self.settings, started))
        await page.wait_for_url(
            lambda url: "/account/login" not in str(url),
            timeout=self.settings.hh_browser_timeout_seconds * 1000,
        )
        await page.goto(
            self.settings.hh_resumes_url,
            wait_until="domcontentloaded",
            timeout=self.settings.hh_browser_timeout_seconds * 1000,
        )
        if await self._is_login_page(page):
            raise ResumeAuthRequired("hh.ru не принял код авторизации")

    async def _is_login_page(self, page) -> bool:
        if "/account/login" in page.url:
            return True
        return await page.locator('[data-qa="account-login-form"]').count() > 0

    async def _dismiss_overlays(self, page) -> None:
        for name in ("Понятно", "Закрыть"):
            button = page.get_by_role("button", name=name, exact=True)
            if await button.count() and await button.first.is_visible():
                # После входа hh.ru кратко оставляет поверх страницы
                # анимационный overlay, который перехватывает pointer-events.
                # Кнопка уже однозначно найдена по роли и подписи.
                await button.first.click(force=True)
                await page.wait_for_timeout(200)
        await page.keyboard.press("Escape")

    async def _read_cards(self, page) -> list[BrowserResume]:
        await page.wait_for_timeout(1200)
        card_locators = page.locator('[data-qa="resume"]')
        cards: list[BrowserResume] = []
        for index in range(await card_locators.count()):
            card = card_locators.nth(index)
            title_node = card.locator('[data-qa="resume-title"]')
            link = card.locator('a[data-qa^="resume-card-link-"]').first
            if not await title_node.count() or not await link.count():
                continue
            title = (await title_node.inner_text()).strip()
            url = await link.get_attribute("href")
            resume_id = (await link.get_attribute("data-qa") or "").removeprefix(
                "resume-card-link-"
            )
            action = card.locator('[data-qa="resume-update-button"]')
            action_text = (
                normalize_action_text(await action.inner_text()) if await action.count() else ""
            )
            if resume_id and title:
                cards.append(
                    BrowserResume(resume_id, title, url, action_text, index)
                )
        if not cards and await self._is_login_page(page):
            raise ResumeAuthRequired("Сессия hh.ru истекла")
        if not cards:
            raise ResumeBrowserError("На странице hh.ru не найдены карточки резюме")
        return cards

    def _save_cards(self, cards: list[BrowserResume]) -> None:
        now = utcnow()
        db = SessionLocal()
        try:
            seen = {card.resume_id for card in cards}
            for card in cards:
                row = db.get(ResumePromotion, card.resume_id)
                if row is None:
                    row = ResumePromotion(resume_id=card.resume_id)
                    db.add(row)
                row.title = card.title
                row.url = card.url
                row.remote_status = card.action_text
                row.available = True
                row.last_seen_at = now
            for row in db.query(ResumePromotion).all():
                if row.resume_id not in seen:
                    row.available = False
            db.commit()
        finally:
            db.close()

    async def _raise_due(self, page, cards: list[BrowserResume]) -> int:
        card_by_id = {card.resume_id: card for card in cards}
        db = SessionLocal()
        raised = 0
        try:
            rows = (
                db.query(ResumePromotion)
                .filter(ResumePromotion.auto_raise.is_(True), ResumePromotion.available.is_(True))
                .order_by(ResumePromotion.title.asc())
                .all()
            )
            now = utcnow()
            for row in rows:
                due = next_raise_at(row, self.settings.hh_resume_raise_interval_hours)
                if due is not None and now < due:
                    continue
                card = card_by_id.get(row.resume_id)
                if card is None or not card.can_raise:
                    continue
                row.last_attempt_at = utcnow()
                db.commit()
                try:
                    await self._click_raise(page, card)
                except Exception as exc:
                    row.last_error = f"{type(exc).__name__}: {exc}"
                    db.commit()
                    continue
                row.last_success_at = utcnow()
                row.last_error = None
                row.remote_status = "Поднято"
                db.commit()
                raised += 1
                await page.wait_for_timeout(self.settings.hh_resume_action_delay_seconds * 1000)
            return raised
        finally:
            db.close()

    async def _click_raise(self, page, card: BrowserResume) -> None:
        resume_card = page.locator('[data-qa="resume"]').nth(card.card_index)
        action = resume_card.locator('[data-qa="resume-update-button"]')
        if normalize_action_text(await action.inner_text()) != RAISE_TEXT:
            raise ResumeBrowserError(f"Кнопка резюме «{card.title}» уже недоступна")
        async with page.expect_response(
            lambda response: RAISE_ENDPOINT_PART in response.url,
            timeout=self.settings.hh_browser_timeout_seconds * 1000,
        ) as response_info:
            await action.click()
        response = await response_info.value
        if response.status != 200:
            raise ResumeBrowserError(f"hh.ru вернул HTTP {response.status} при поднятии")
        if (await response.text()).strip() != "1":
            raise ResumeBrowserError("hh.ru не подтвердил поднятие резюме")
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(300)
