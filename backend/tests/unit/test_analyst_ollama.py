"""Юнит-тесты клиента Ollama (`services.analyst.OllamaClient`).

Сеть не используется: запросы перехватывает `httpx.MockTransport`. Проверяются
автоопределение модели (`/api/tags`), тело `/api/chat` (`format=json`,
`stream=false`, температура/контекст) и деградация в `OllamaUnavailableError`.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from core.config import Settings
from services.analyst import OllamaClient, OllamaUnavailableError

MODEL = "test-model:1b"


def _settings(**overrides: Any) -> Settings:
    """Настройки с явными значениями Ollama (не зависят от `.env`)."""
    base: dict[str, Any] = {
        "environment": "ci",
        "ollama_base_url": "http://ollama.test",
        "ollama_model": MODEL,
        "ollama_timeout_sec": 5.0,
    }
    base.update(overrides)
    return Settings(**base)


async def test_configured_model_is_used_without_tags_request() -> None:
    """Настроенная модель не требует обращения к `/api/tags`."""
    client = OllamaClient(
        _settings(),
        transport=httpx.MockTransport(
            lambda request: pytest.fail(f"неожиданный запрос {request.url}")
        ),
    )

    assert await client.resolve_model() == MODEL


async def test_auto_model_skips_embedding_and_coder() -> None:
    """Пустой OLLAMA_MODEL: пропускаем embedding и coder, берём первую chat-модель."""

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/tags"
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "nomic-embed-text:latest"},
                    {"name": "bge-m3:latest"},
                    {"name": "qwen2.5-coder:7b"},
                    {"name": "qwen2.5:3b"},
                    {"name": "llama3.2:1b"},
                ]
            },
        )

    client = OllamaClient(_settings(ollama_model=""), transport=httpx.MockTransport(handler))

    assert await client.resolve_model() == "qwen2.5:3b"


async def test_only_coder_models_falls_back_to_first_non_embedding() -> None:
    """Если остались только coder-модели, берём первую из них (они тоже chat)."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "nomic-embed-text:latest"},
                    {"name": "qwen2.5-coder:7b"},
                    {"name": "deepseek-coder:6.7b"},
                ]
            },
        )

    client = OllamaClient(_settings(ollama_model=""), transport=httpx.MockTransport(handler))

    assert await client.resolve_model() == "qwen2.5-coder:7b"


async def test_no_chat_models_raises_unavailable() -> None:
    """Только embedding-модели — понятная ошибка с подсказкой `ollama pull`."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"models": [{"name": "nomic-embed-text:latest"}]})

    client = OllamaClient(_settings(ollama_model=""), transport=httpx.MockTransport(handler))

    with pytest.raises(OllamaUnavailableError) as exc_info:
        await client.resolve_model()
    assert "ollama pull" in str(exc_info.value)


async def test_chat_sends_json_format_and_returns_content() -> None:
    """`/api/chat` получает `format=json`, `stream=false` и параметры генерации."""
    captured: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chat"
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={"message": {"content": '{"verdict": "neutral"}'}, "done": True},
        )

    client = OllamaClient(_settings(), transport=httpx.MockTransport(handler))
    content, model = await client.chat([{"role": "user", "content": "привет"}])

    assert model == MODEL
    assert content == '{"verdict": "neutral"}'
    assert captured["model"] == MODEL
    assert captured["format"] == "json"
    assert captured["stream"] is False
    assert captured["options"] == {"temperature": 0.2, "num_ctx": 4096}
    assert captured["messages"] == [{"role": "user", "content": "привет"}]


async def test_chat_connection_error_raises_unavailable() -> None:
    """Нет соединения с Ollama — `OllamaUnavailableError` (сервис уйдёт в fallback)."""

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Ollama недоступна")

    client = OllamaClient(_settings(), transport=httpx.MockTransport(handler))

    with pytest.raises(OllamaUnavailableError) as exc_info:
        await client.chat([{"role": "user", "content": "привет"}])
    assert "/api/chat" in str(exc_info.value)


async def test_empty_chat_content_raises_unavailable() -> None:
    """Пустой `message.content` — ошибка, а не пустой отчёт."""

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"message": {"content": "   "}})

    client = OllamaClient(_settings(), transport=httpx.MockTransport(handler))

    with pytest.raises(OllamaUnavailableError):
        await client.chat([{"role": "user", "content": "привет"}])
