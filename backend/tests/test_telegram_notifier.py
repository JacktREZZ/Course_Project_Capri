"""Tests run against httpx.MockTransport: no network, no real bot token needed."""

import asyncio
import json
import logging

import httpx
import pytest

from app.services import telegram_notifier as tn
from app.services.telegram_notifier import (
    TelegramAuthError, TelegramNetworkError, TelegramNotifier,
    TelegramRateLimitError, TelegramRequestError, escape_markdown_v2, split_message,
)

TOKEN = "123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
OK = lambda mid=1: httpx.Response(200, json={"ok": True, "result": {"message_id": mid}})  # noqa: E731
ERR = lambda code, desc, **extra: httpx.Response(  # noqa: E731
    code, json={"ok": False, "error_code": code, "description": desc, **extra}
)


@pytest.fixture(autouse=True)
def no_real_sleep(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(d):
        sleeps.append(d)

    monkeypatch.setattr(tn.asyncio, "sleep", fake_sleep)
    return sleeps


def make(handler, **kw):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return TelegramNotifier(TOKEN, 42, client=client, **kw)


def run(coro):
    return asyncio.run(coro)


def test_sends_to_official_endpoint_with_markdown_payload():
    seen = {}

    def handler(req):
        seen["url"], seen["body"] = str(req.url), json.loads(req.content)
        return OK(77)

    assert run(make(handler).send("*hello*")) == [77]
    assert seen["url"] == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert seen["body"]["chat_id"] == 42
    assert seen["body"]["text"] == "*hello*"
    assert seen["body"]["parse_mode"] == "MarkdownV2"
    assert seen["body"]["link_preview_options"] == {"is_disabled": True}


def test_markdown_rejection_falls_back_to_plain_text():
    bodies = []

    def handler(req):
        b = json.loads(req.content)
        bodies.append(b)
        if "parse_mode" in b:
            return ERR(400, "Bad Request: can't parse entities: Can't find end of the entity")
        return OK(5)

    assert run(make(handler).send("snake_case_name *oops")) == [5]
    assert len(bodies) == 2 and "parse_mode" not in bodies[1]


def test_other_400_is_not_retried_or_downgraded():
    calls = []

    def handler(req):
        calls.append(1)
        return ERR(400, "Bad Request: chat not found")

    with pytest.raises(TelegramRequestError) as e:
        run(make(handler).send("x"))
    assert "chat not found" in e.value.description and len(calls) == 1


def test_bad_token_raises_auth_error_without_retry():
    calls = []
    with pytest.raises(TelegramAuthError):
        run(make(lambda r: (calls.append(1), ERR(401, "Unauthorized"))[1]).send("x"))
    assert len(calls) == 1


def test_forbidden_bot_blocked_is_request_error():
    with pytest.raises(TelegramRequestError) as e:
        run(make(lambda r: ERR(403, "Forbidden: bot was blocked by the user")).send("x"))
    assert e.value.status_code == 403


def test_rate_limit_honours_retry_after_then_succeeds(no_real_sleep):
    answers = iter([ERR(429, "Too Many Requests", parameters={"retry_after": 3}), OK(9)])
    assert run(make(lambda r: next(answers)).send("x")) == [9]
    assert no_real_sleep == [pytest.approx(3.1)]


def test_rate_limit_longer_than_max_wait_raises_immediately(no_real_sleep):
    with pytest.raises(TelegramRateLimitError) as e:
        run(make(lambda r: ERR(429, "Too Many Requests", parameters={"retry_after": 900})).send("x"))
    assert e.value.retry_after == 900 and no_real_sleep == []


def test_server_errors_retry_with_backoff_then_give_up(no_real_sleep):
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(502, text="<html>Bad Gateway</html>")

    with pytest.raises(TelegramNetworkError):
        run(make(handler, max_retries=2).send("x"))
    assert len(calls) == 3 and len(no_real_sleep) == 2 and no_real_sleep[1] > no_real_sleep[0]


def test_network_error_retries_and_recovers():
    state = {"n": 0}

    def handler(req):
        state["n"] += 1
        if state["n"] < 3:
            raise httpx.ConnectError("boom", request=req)
        return OK(3)

    assert run(make(handler).send("x")) == [3]


def test_network_error_message_never_contains_token():
    def handler(req):
        raise httpx.ConnectError(f"failed for {req.url}", request=req)  # a hostile str(exc)

    with pytest.raises(TelegramNetworkError) as e:
        run(make(handler, max_retries=0).send("x"))
    assert TOKEN not in str(e.value) and "***" in str(e.value)
    assert e.value.__cause__ is None


def test_long_message_is_split_and_all_parts_sent():
    sent = []

    def handler(req):
        sent.append(json.loads(req.content)["text"])
        return OK(len(sent))

    text = "\n".join(f"line {i} " + "x" * 90 for i in range(120))  # ~11k chars
    ids = run(make(handler).send(text))
    assert len(ids) == len(sent) >= 3 and all(len(c) <= 4096 for c in sent)
    assert "".join(sent).replace("\n", "").replace(" ", "") == text.replace("\n", "").replace(" ", "")


def test_split_message_edge_cases():
    assert split_message("short") == ["short"]
    assert split_message("a" * 10, limit=4) == ["aaaa", "aaaa", "aa"]  # no whitespace: hard cut
    assert all(len(c) <= 5 for c in split_message("one two three four five six", limit=5))


def test_escape_markdown_v2():
    assert escape_markdown_v2("a_b*c.d!") == r"a\_b\*c\.d\!"
    assert escape_markdown_v2("1+1=2 (ok) [x] \\") == r"1\+1\=2 \(ok\) \[x\] \\"


def test_empty_message_and_bad_config_rejected():
    with pytest.raises(ValueError):
        run(make(lambda r: OK()).send("   "))
    with pytest.raises(ValueError):
        TelegramNotifier("not-a-token", 1)
    with pytest.raises(ValueError):
        TelegramNotifier(TOKEN, "")


def test_httpx_request_log_line_has_token_redacted(caplog):
    # The real httpx logs the full URL at INFO. Our filter must hide the token.
    make(lambda r: OK())  # registers the filter
    with caplog.at_level(logging.INFO, logger="httpx"):
        logging.getLogger("httpx").info('HTTP Request: POST %s "HTTP/1.1 200 OK"', f"https://api.telegram.org/bot{TOKEN}/sendMessage")
    assert TOKEN not in caplog.text and "bot***/sendMessage" in caplog.text
