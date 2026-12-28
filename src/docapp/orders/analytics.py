"""Статистика «Приказов» за месяц (ADR-0047).

Считается по сохранённым ответам и комментариям. Формулы собраны здесь, чтобы
их можно было проверить без HTTP и без LLM: `summarize` получает уже готовые
строки из хранилища. Период — календарный месяц `ГГГГ-ММ` (по умолчанию
текущий), как и выбор месяца в интерфейсе.
"""

from __future__ import annotations

import calendar
from datetime import datetime
from typing import Any, Callable

MONTHS_RU: tuple[str, ...] = (
    "январь",
    "февраль",
    "март",
    "апрель",
    "май",
    "июнь",
    "июль",
    "август",
    "сентябрь",
    "октябрь",
    "ноябрь",
    "декабрь",
)


def month_key(value: str | None, now: datetime | None = None) -> str:
    """Нормализовать месяц `ГГГГ-ММ`; пусто — текущий месяц."""
    if value is None or not str(value).strip():
        return (now or datetime.now()).strftime("%Y-%m")
    text = str(value).strip()
    try:
        parsed = datetime.strptime(text, "%Y-%m")
    except ValueError as exc:
        raise ValueError("Месяц должен быть в формате ГГГГ-ММ") from exc
    if len(text) != 7:
        raise ValueError("Месяц должен быть в формате ГГГГ-ММ")
    return parsed.strftime("%Y-%m")


def month_bounds(month: str) -> tuple[str, str, int]:
    """Границы месяца: первое и последнее число (ISO-даты) и число дней."""
    parsed = datetime.strptime(month, "%Y-%m")
    last_day = calendar.monthrange(parsed.year, parsed.month)[1]
    return (
        f"{parsed.year:04d}-{parsed.month:02d}-01",
        f"{parsed.year:04d}-{parsed.month:02d}-{last_day:02d}",
        last_day,
    )


def month_label(month: str) -> str:
    """Подпись месяца для интерфейса: «декабрь 2026»."""
    parsed = datetime.strptime(month, "%Y-%m")
    return f"{MONTHS_RU[parsed.month - 1]} {parsed.year}"


def _number(value: object) -> float:
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


def _average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def summarize(
    answers: list[dict],
    comments_by_answer: dict[int, list[dict]],
    *,
    month: str,
    employee_name: Callable[[int], str] | None = None,
) -> dict:
    """Собрать показатели месяца из строк ответов и комментариев.

    `not_in_corpus_share` — доля отказов «в корпусе нет», `defect_share` — доля
    ответов с неподтверждёнными цитатами. Средняя стоимость считается на все
    вопросы (NULL-стоимость считается нулём, а не пропуском), средняя задержка —
    только по ответам, где задержка известна. `returning_share` — доля сотрудников,
    задавших за месяц не один вопрос.
    """
    name = employee_name or (lambda employee_id: f"Сотрудник #{employee_id}")
    first_day, last_day, days_in_month = month_bounds(month)
    total = len(answers)

    def comments_of(answer_id: int) -> list[dict]:
        return comments_by_answer.get(int(answer_id), [])

    employee_ids = sorted({int(row["employee_id"]) for row in answers})
    per_employee: dict[int, list[dict]] = {employee_id: [] for employee_id in employee_ids}
    per_day: dict[str, list[dict]] = {}
    for row in answers:
        per_employee.setdefault(int(row["employee_id"]), []).append(row)
        day = str(row["created_at"])[:10]
        per_day.setdefault(day, []).append(row)

    def bucket(rows: list[dict]) -> dict[str, Any]:
        comments = [comment for row in rows for comment in comments_of(row["id"])]
        latencies = [
            float(row["latency_ms"])
            for row in rows
            if row.get("latency_ms") is not None
        ]
        return {
            "questions": len(rows),
            "unique_employees": len({int(row["employee_id"]) for row in rows}),
            "not_in_corpus": sum(not bool(row["in_corpus"]) for row in rows),
            "defects": sum(bool(row["defect"]) for row in rows),
            "prompt_tokens": int(sum(_number(row.get("prompt_tokens")) for row in rows)),
            "completion_tokens": int(
                sum(_number(row.get("completion_tokens")) for row in rows)
            ),
            "cost_total": sum(_number(row.get("cost_rub")) for row in rows),
            "latency_avg_ms": _average(latencies),
            "comments": len(comments),
        }

    all_comments = [comment for row in answers for comment in comments_of(row["id"])]
    answer_ids_by_mark: dict[str, set[int]] = {
        "ok": set(),
        "неточно": set(),
        "ошибка": set(),
    }
    for row in answers:
        for comment in comments_of(row["id"]):
            mark = comment.get("mark")
            if mark in answer_ids_by_mark:
                answer_ids_by_mark[mark].add(int(row["id"]))

    prompt_tokens = int(sum(_number(row.get("prompt_tokens")) for row in answers))
    completion_tokens = int(sum(_number(row.get("completion_tokens")) for row in answers))
    cost_total = sum(_number(row.get("cost_rub")) for row in answers)
    defects = sum(bool(row["defect"]) for row in answers)
    latencies = [
        float(row["latency_ms"])
        for row in answers
        if row.get("latency_ms") is not None
    ]

    returning = sum(1 for rows in per_employee.values() if len(rows) >= 2)
    questions_by_employee = {
        employee_id: len(rows) for employee_id, rows in per_employee.items()
    }
    unique = len(employee_ids)
    answers_with_comments = sum(1 for row in answers if comments_of(row["id"]))
    in_corpus = total - sum(not bool(row["in_corpus"]) for row in answers)

    by_day = []
    for day in sorted(per_day):
        row = {"date": day}
        row.update(bucket(per_day[day]))
        by_day.append(row)

    by_employee = []
    for employee_id in sorted(
        employee_ids, key=lambda value: (-questions_by_employee[value], value)
    ):
        row = {
            "employee_id": employee_id,
            "employee": name(employee_id),
            "employee_name": name(employee_id),
        }
        row.update(bucket(per_employee[employee_id]))
        by_employee.append(row)

    return {
        "month": month,
        "label": month_label(month),
        "date_from": first_day,
        "date_to": last_day,
        "days": days_in_month,
        "questions": total,
        "in_corpus": in_corpus,
        "not_in_corpus": total - in_corpus,
        "not_in_corpus_share": (total - in_corpus) / total if total else 0.0,
        "defects": defects,
        "defect_share": defects / total if total else 0.0,
        "unique_employees": unique,
        "unique_askers": unique,
        "questions_per_employee": total / unique if unique else 0.0,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "tokens_total": prompt_tokens + completion_tokens,
        "cost_total": cost_total,
        "cost_avg": cost_total / total if total else 0.0,
        "latency_avg_ms": _average(latencies),
        "latency_max_ms": max(latencies) if latencies else 0.0,
        "comments": len(all_comments),
        "answers_with_comments": answers_with_comments,
        "answers_ok": len(answer_ids_by_mark["ok"]),
        "answers_inaccurate": len(answer_ids_by_mark["неточно"]),
        "answers_error": len(answer_ids_by_mark["ошибка"]),
        "returning_askers": returning,
        "returning_share": returning / unique if unique else 0.0,
        "returning_questions_share": (
            sum(count for count in questions_by_employee.values() if count >= 2) / total
            if total
            else 0.0
        ),
        "active_days": len(per_day),
        "questions_per_day": total / days_in_month if days_in_month else 0.0,
        "questions_per_active_day": total / len(per_day) if per_day else 0.0,
        "by_day": by_day,
        "by_employee": by_employee,
    }
