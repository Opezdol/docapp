"""Ответ «Приказов» через подставной LLM: контекст, JSON, отказ, дефект."""

import asyncio
import json
from pathlib import Path

import pytest

from docapp.orders.config import OrdersConfig
from docapp.orders.service import OrdersAnswerError, OrdersService, _excerpt


FIXTURE = Path(__file__).parent / "fixtures" / "orders"


class FakeLLM:
    def __init__(self, content: str):
        self.content = content
        self.messages = None
        self.kwargs = None
        self.calls = 0
        self.last_usage = None
        self.last_raw_usage = None

    async def complete_chat(self, messages, **kwargs):
        self.calls += 1
        self.messages = messages
        self.kwargs = kwargs
        self.last_usage = {"prompt_tokens": 30, "completion_tokens": 12}
        self.last_raw_usage = {
            "prompt_tokens": 30,
            "completion_tokens": 12,
            "cost": 0.25,
        }
        return self.content


def answer_json(*, in_corpus=True, items=None, answer="Краткий ответ.") -> str:
    return json.dumps(
        {
            "в_корпусе": in_corpus,
            "ответ": answer,
            "пункты": items or [],
        },
        ensure_ascii=False,
    )


def good_item() -> dict:
    return {
        "утверждение": "Переливание проводят после проверки.",
        "цитата": "Переливание компонентов крови проводят только после двукратной проверки.",
        "приказ": "101 от 10.03.2025",
        "страница": 1,
    }


def service(content: str, llm=None):
    fake = llm or FakeLLM(content)
    return (
        OrdersService(
            OrdersConfig(corpus_dir=FIXTURE, top_k=6),
            llm=fake,
        ),
        fake,
    )


@pytest.mark.asyncio
async def test_ask_sends_context_with_zero_temperature_and_no_reasoning():
    svc, fake = service(answer_json(items=[good_item()]))
    result = await svc.ask("целевой гемоглобин")

    assert fake.calls == 1
    assert fake.kwargs == {
        "temperature": 0.0,
        "max_tokens": 3000,
        "reasoning_enabled": False,
        "timeout": 30.0,
        "provider": "venice",
    }
    prompt = fake.messages[0]["content"]
    assert "целевой гемоглобин" in prompt
    assert "101 от 10.03.2025" in prompt
    assert "Короткий ответ" in prompt  # страховочный фрагмент карточки темы
    assert "ВОПРОС:" in prompt
    assert result["в_корпусе"] is True
    assert result["цитат_ок"] == 1
    assert result["цитат_битых"] == 0
    assert result["дефект"] is False
    assert result["пункты"][0]["цитата_проверена"] is True
    assert result["usage"]["cost"] == 0.25
    assert result["latency_ms"] >= 0


@pytest.mark.asyncio
async def test_answer_without_confirmed_citations_is_flagged_as_defect():
    bad = {
        "утверждение": "Выдуманный тезис",
        "цитата": "Такой цитаты в приказе нет.",
        "приказ": "101 от 10.03.2025",
        "страница": 1,
    }
    svc, _ = service(answer_json(items=[bad]))
    result = await svc.ask("целевой гемоглобин")

    assert result["в_корпусе"] is True
    assert result["цитат_ок"] == 0
    assert result["цитат_битых"] == 1
    assert result["дефект"] is True
    assert "дефект" in result["предупреждение"].lower()


@pytest.mark.asyncio
async def test_no_answer_in_corpus_returns_exact_refusal_and_drops_points():
    svc, _ = service(
        answer_json(
            in_corpus=False,
            items=[good_item()],
            answer="Модель придумала ответ.",
        )
    )
    result = await svc.ask("целевой гемоглобин")

    assert result["в_корпусе"] is False
    assert result["ответ"] == "В корпусе ответа нет."
    assert result["пункты"] == []
    assert result["дефект"] is False


@pytest.mark.asyncio
async def test_question_without_search_hits_does_not_call_llm():
    svc, fake = service(answer_json(items=[good_item()]))
    result = await svc.ask("совершенно неизвестный термин")

    assert fake.calls == 0
    assert result["в_корпусе"] is False
    assert result["ответ"] == "В корпусе ответа нет."
    assert result["usage"] is None
    assert result["найдено"] == []


@pytest.mark.asyncio
async def test_cancelled_order_is_not_passed_to_llm():
    svc, fake = service(answer_json(items=[good_item()]))
    result = await svc.ask("утилизация отходов")

    assert fake.calls == 0
    assert result["в_корпусе"] is False


@pytest.mark.asyncio
async def test_invalid_json_from_llm_is_a_service_error():
    svc, _ = service("это не JSON")
    with pytest.raises(OrdersAnswerError):
        await svc.ask("целевой гемоглобин")


@pytest.mark.asyncio
async def test_json_in_markdown_fence_is_accepted():
    content = "```json\n" + answer_json(items=[good_item()]) + "\n```"
    svc, _ = service(content)
    result = await svc.ask("целевой гемоглобин")
    assert result["в_корпусе"] is True
    assert result["цитат_ок"] == 1


class SlowUsageLLM(FakeLLM):
    """Сначала считает вызов, потом отдаёт usage с его номером."""

    def __init__(self):
        super().__init__(answer_json(items=[good_item()]))

    async def complete_chat(self, messages, **kwargs):
        self.calls += 1
        current = self.calls
        await asyncio.sleep(0.01)
        self.last_usage = {"prompt_tokens": 10, "completion_tokens": 5}
        self.last_raw_usage = {"cost": current}
        return self.content


@pytest.mark.asyncio
async def test_concurrent_answers_do_not_mix_usage():
    svc, _ = service("", llm=SlowUsageLLM())
    first, second = await asyncio.gather(
        svc.ask("целевой гемоглобин"),
        svc.ask("целевой гемоглобин"),
    )
    assert sorted([first["usage"]["cost"], second["usage"]["cost"]]) == [1, 2]


def test_long_section_keeps_query_relevant_paragraph_and_its_quote():
    long_text = "\n\n".join(
        ["Вводный абзац. " * 60]
        + [f"Посторонний абзац номер {i}. " * 20 for i in range(8)]
        + [
            "13. При длительной операции повторная доза вводится через 4 часа.\n\n"
            "> При длительной операции повторная доза вводится через 4 часа.\n\n"
            "— стр. 2"
        ]
    )
    excerpt = _excerpt(long_text, "когда повторять дозу", 1000)

    assert "повторная доза вводится через 4 часа" in excerpt
    assert "— стр. 2" in excerpt
    assert len(excerpt) <= 1000
