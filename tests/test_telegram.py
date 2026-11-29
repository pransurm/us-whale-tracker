import httpx
import pytest
import respx

from whale_tracker.alerts import telegram
from whale_tracker.config import settings

TOKEN = "123456:SECRET-TOKEN-VALUE"


@pytest.fixture(autouse=True)
def _creds(monkeypatch) -> None:
    monkeypatch.setattr(settings, "telegram_bot_token", TOKEN)
    monkeypatch.setattr(settings, "telegram_chat_id", "987654")


@respx.mock
def test_send_telegram_message_success() -> None:
    route = respx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").mock(
        return_value=httpx.Response(200, json={"ok": True})
    )
    assert telegram.send_telegram_message("<b>hi</b>") is True
    assert route.calls[0].request.read() and b'"chat_id":"987654"' in route.calls[0].request.read()


@respx.mock
def test_send_telegram_message_reports_reason_without_token() -> None:
    respx.post(f"https://api.telegram.org/bot{TOKEN}/sendMessage").mock(
        return_value=httpx.Response(
            403, json={"ok": False, "error_code": 403, "description": "Forbidden: bot can't initiate conversation with a user"}
        )
    )
    with pytest.raises(telegram.TelegramSendError) as exc:
        telegram.send_telegram_message("<b>hi</b>")
    msg = str(exc.value)
    assert "403" in msg and "can't initiate conversation" in msg
    assert "SECRET" not in msg and "api.telegram.org" not in msg


def test_send_telegram_message_without_creds_is_noop(monkeypatch) -> None:
    monkeypatch.setattr(settings, "telegram_bot_token", "")
    assert telegram.send_telegram_message("x") is False
