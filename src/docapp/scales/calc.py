"""Шкалы: пункты, баллы и зоны (ТЗ-шкалы, ADR-0028).

Единственное место, где объявлены шкалы: пункты, сколько баллов даёт ответ и
где кончается зона. Роутер только читает форму и отдаёт шаблон — шаблон ничего
не считает.

Модуль ничего не хранит (`schema=None`): балл считается на каждый запрос из
ответов формы и живёт только в отрисованной странице. Ни ФИО, ни даты, ни
записи анестезии модуль не знает — связи с `records` у него нет.

Формулировки и пороги — по первоисточникам шкал:

- STOP-BANG — Chung et al., 2008, восемь пунктов по 1 баллу;
- Apfel — Apfel et al., 1999, четыре фактора по 1 баллу;
- Aldrete (модифицированная) — пять критериев по 0–2 балла;
- Nu-DESC — Gaudreau et al., 2006, пять пунктов по 0–2 балла;
- P-POSSUM — POSSUM (Copeland et al., 1991) с уравнением Portsmouth
  (Prytherch et al., 1998): 12 физиологических и 6 операционных признаков
  по 1/2/4/8 баллов, летальность — логистическая функция двух сумм.

Незаполненный пункт считается нулевым: шкалы аддитивные, и сумма с неизвестным
слагаемым не существует (ADR-0028). У P-POSSUM сумма двух частей идёт в
формулу, поэтому незаполненный пункт занижает прогноз летальности — об этом
сказано на самой странице.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence


@dataclass(frozen=True)
class Option:
    """Вариант ответа: значение в форме и подпись на странице."""

    value: int
    label: str


@dataclass(frozen=True)
class Item:
    """Пункт шкалы.

    `points` идёт параллельно `options`: баллы за каждый вариант ответа.
    `shared` помечает пункт, который берётся из общего поля: сейчас это «Пол»
    в STOP-BANG и Apfel — одно поле питает обе шкалы.
    `field` — имя поля в форме, если оно отличается от `key`: у Apfel общий
    «Пол» лежит в отдельном поле `sex_apfel`, чтобы две группы радиокнопок на
    одной странице не слились в одну (ТЗ §4).
    """

    key: str
    label: str
    options: tuple[Option, ...]
    points: tuple[int, ...]
    shared: bool = False
    hint: str = ""
    field: str = ""
    block: str = ""


#: Общие поля: пункт с `shared=True` берёт ответ из любого поля своей группы.
SHARED_FIELDS: dict[str, tuple[str, ...]] = {"sex": ("sex", "sex_apfel")}


@dataclass(frozen=True)
class Band:
    """Зона шкалы: баллы до `top` включительно и что они означают."""

    top: int
    label: str


@dataclass(frozen=True)
class Block:
    """Часть шкалы со своей суммой: физиологическая и операционная у P-POSSUM.

    У обычной шкалы частей нет — балл один, зона по нему.
    """

    key: str
    label: str


@dataclass(frozen=True)
class Scale:
    """Шкала целиком: пункты, зоны и оговорки для справочного блока.

    `kind` говорит, как получить результат: `sum` — сумма и зона (`bands`),
    `possum` — две суммы частей (`blocks`) и уравнение Portsmouth.
    """

    key: str
    title: str
    stage: str
    items: tuple[Item, ...]
    bands: tuple[Band, ...] = ()
    notes: tuple[str, ...] = ()
    blocks: tuple[Block, ...] = ()
    kind: str = "sum"

    @property
    def max_points(self) -> int:
        """Максимум баллов — сумма лучших ответов по всем пунктам."""
        return sum(max(item.points) for item in self.items)


def score_item(
    key: str,
    label: str,
    *options: tuple[int, str],
    block: str = "",
    hint: str = "",
) -> Item:
    """Пункт, у которого вариант ответа И ЕСТЬ его балл (сетка POSSUM).

    Баллы берутся из самих вариантов: переписать одно и не поправить другое
    здесь невозможно.
    """
    return Item(
        key,
        label,
        tuple(Option(points, text) for points, text in options),
        tuple(points for points, _ in options),
        hint=hint,
        block=block,
    )


#: Ответ «да/нет» — большинство пунктов STOP-BANG и Apfel.
YES_NO: tuple[Option, ...] = (Option(0, "Нет"), Option(1, "Да"))

#: Общий пункт «Пол»: в STOP-BANG балл даёт мужской пол, в Apfel — женский.
SEX: tuple[Option, ...] = (Option(0, "Мужской"), Option(1, "Женский"))

#: Три варианта оценки у Aldrete и Nu-DESC.
LEVELS: tuple[Option, ...] = (
    Option(2, "Выражено"),
    Option(1, "Слабо или периодически"),
    Option(0, "Нет"),
)


STOP_BANG = Scale(
    key="stop_bang",
    title="STOP-BANG",
    stage="до анестезии",
    items=(
        Item("snore", "Храп", YES_NO, (0, 1), hint="громкий, слышно за дверью"),
        Item("tired", "Усталость", YES_NO, (0, 1), hint="сонливость, утомляемость днём"),
        Item("apnea", "Остановки дыхания", YES_NO, (0, 1), hint="кто-то наблюдал во сне"),
        Item(
            "pressure",
            "Давление",
            YES_NO,
            (0, 1),
            hint="повышенное артериальное давление: диагноз или лечение",
        ),
        Item("bmi", "ИМТ больше 35", YES_NO, (0, 1)),
        Item("age", "Возраст старше 50", YES_NO, (0, 1)),
        Item("neck", "Окружность шеи больше 40 см", YES_NO, (0, 1)),
        Item("sex", "Пол", SEX, (1, 0), shared=True),
    ),
    bands=(
        Band(2, "низкий риск СОАС"),
        Band(4, "промежуточный риск СОАС"),
        Band(8, "высокий риск СОАС"),
    ),
)


APFEL = Scale(
    key="apfel",
    title="Apfel",
    stage="до анестезии",
    items=(
        Item("sex", "Пол", SEX, (0, 1), shared=True, field="sex_apfel"),
        Item("non_smoker", "Не курит", YES_NO, (0, 1)),
        Item("history", "ПОТР или укачивание в анамнезе", YES_NO, (0, 1)),
        Item("opioids", "Планируются послеоперационные опиоиды", YES_NO, (0, 1)),
    ),
    bands=(
        Band(0, "риск ПОТР около 10%"),
        Band(1, "риск ПОТР около 21%"),
        Band(2, "риск ПОТР около 39%"),
        Band(3, "риск ПОТР около 61%"),
        Band(4, "риск ПОТР около 79%"),
    ),
)


ALDRETE = Scale(
    key="aldrete",
    title="Aldrete",
    stage="после анестезии",
    items=(
        Item(
            "activity",
            "Активность",
            (
                Option(2, "Произвольные движения всеми конечностями"),
                Option(1, "Движения двумя конечностями"),
                Option(0, "Не двигается"),
            ),
            (2, 1, 0),
        ),
        Item(
            "breathing",
            "Дыхание",
            (
                Option(2, "Дышит глубоко, кашляет"),
                Option(1, "Поверхностное, одышка"),
                Option(0, "Апноэ или ИВЛ"),
            ),
            (2, 1, 0),
        ),
        Item(
            "circulation",
            "Кровообращение",
            (
                Option(2, "АД в пределах ±20% от дооперационного"),
                Option(1, "АД ±20–50% от дооперационного"),
                Option(0, "АД более ±50% от дооперационного"),
            ),
            (2, 1, 0),
        ),
        Item(
            "consciousness",
            "Сознание",
            (
                Option(2, "Полностью в сознании"),
                Option(1, "Пробуждается по требованию"),
                Option(0, "Не реагирует"),
            ),
            (2, 1, 0),
        ),
        Item(
            "saturation",
            "Насыщение кислородом",
            (
                Option(2, "SpO₂ больше 92% на воздухе"),
                Option(1, "Нужен кислород, чтобы SpO₂ был больше 90%"),
                Option(0, "SpO₂ меньше 90% даже с кислородом"),
            ),
            (2, 1, 0),
        ),
    ),
    bands=(
        Band(8, "не готова к переводу"),
        Band(10, "готовность к переводу в отделение"),
    ),
    notes=(
        "Шкалу принято повторять в динамике: перевод разрешает последняя оценка.",
    ),
)


NU_DESC = Scale(
    key="nu_desc",
    title="Nu-DESC",
    stage="после анестезии",
    items=(
        Item(
            "disorientation",
            "Дезориентация",
            LEVELS,
            (2, 1, 0),
            hint="в месте, времени, собственной личности",
        ),
        Item(
            "behaviour",
            "Неадекватное поведение",
            LEVELS,
            (2, 1, 0),
            hint="пытается снять датчики, катетеры; небезопасные действия",
        ),
        Item(
            "communication",
            "Неадекватная коммуникация",
            LEVELS,
            (2, 1, 0),
            hint="бессвязная речь, отсутствие контакта",
        ),
        Item("illusions", "Иллюзии и галлюцинации", LEVELS, (2, 1, 0)),
        Item(
            "retardation",
            "Психомоторная заторможенность",
            LEVELS,
            (2, 1, 0),
            hint="замедленность, редкие реакции",
        ),
    ),
    bands=(
        Band(1, "отрицательный скрининг"),
        Band(10, "положительный скрининг"),
    ),
)


#: Части P-POSSUM: два своих балла, которые идут в уравнение двумя слагаемыми.
PHYSIOLOGICAL = Block("physiological", "Физиологическая оценка")
OPERATIVE = Block("operative", "Операционная оценка")

#: Уравнение Portsmouth для летальности (Prytherch et al., 1998):
#: ln(R / (1 - R)) = свободный член + k1 * физиологический + k2 * операционный.
POSSUM_MORTALITY = (-9.065, 0.1692, 0.1550)


P_POSSUM = Scale(
    key="p_possum",
    title="P-POSSUM",
    stage="операционный риск",
    blocks=(PHYSIOLOGICAL, OPERATIVE),
    kind="possum",
    items=(
        # ── 12 физиологических признаков: балл 12–88 ──────────────────
        score_item(
            "age",
            "Возраст",
            (1, "60 лет и меньше"),
            (2, "61–70 лет"),
            (4, "71 год и больше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "cardiac",
            "Сердечные признаки",
            (1, "Нет недостаточности"),
            (2, "Диуретики, дигоксин, антиангинальные или гипотензивные"),
            (4, "Отёки, варфарин, пограничная кардиомегалия"),
            (8, "Повышенное ЦВД, кардиомегалия"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "respiratory",
            "Дыхательные признаки",
            (1, "Нет одышки"),
            (2, "Одышка при нагрузке, лёгкая ХОБЛ"),
            (4, "Одышка при подъёме на один этаж, ХОБЛ средней тяжести"),
            (8, "Одышка в покое (ЧД 30 и больше), фиброз или уплотнение"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "systolic",
            "Систолическое давление, мм рт. ст.",
            (1, "110–130"),
            (2, "100–109 или 131–170"),
            (4, "90–99 или 171 и выше"),
            (8, "89 и ниже"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "pulse",
            "Пульс, в минуту",
            (1, "50–80"),
            (2, "40–49 или 81–100"),
            (4, "101–120"),
            (8, "39 и ниже или 121 и выше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "gcs",
            "Шкала комы Глазго",
            (1, "15"),
            (2, "12–14"),
            (4, "9–11"),
            (8, "8 и меньше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "hb",
            "Гемоглобин, г/л",
            (1, "130–160"),
            (2, "115–129 или 161–170"),
            (4, "100–114 или 171–180"),
            (8, "99 и ниже или 181 и выше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "wbc",
            "Лейкоциты, ×10⁹/л",
            (1, "4–10"),
            (2, "3,1–4 или 10,1–20"),
            (4, "3 и ниже или 20,1 и выше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "urea",
            "Мочевина, ммоль/л",
            (1, "7,5 и меньше"),
            (2, "7,6–10"),
            (4, "10,1–15"),
            (8, "15,1 и выше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "sodium",
            "Натрий, ммоль/л",
            (1, "136 и выше"),
            (2, "131–135"),
            (4, "126–130"),
            (8, "125 и ниже"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "potassium",
            "Калий, ммоль/л",
            (1, "3,5–5,0"),
            (2, "3,2–3,4 или 5,1–5,3"),
            (4, "2,9–3,1 или 5,4–5,9"),
            (8, "2,8 и ниже или 6,0 и выше"),
            block=PHYSIOLOGICAL.key,
        ),
        score_item(
            "ecg",
            "ЭКГ",
            (1, "Норма"),
            (4, "Фибрилляция предсердий, 60–90 в минуту"),
            (8, "Другой аномальный ритм, экстрасистолы 5 в минуту и чаще, "
                "зубцы Q или изменения ST/T"),
            block=PHYSIOLOGICAL.key,
        ),
        # ── 6 операционных признаков: балл 6–44 ───────────────────────
        score_item(
            "severity",
            "Объём операции",
            (1, "Малая"),
            (2, "Средняя"),
            (4, "Крупная"),
            (8, "Очень крупная"),
            block=OPERATIVE.key,
        ),
        score_item(
            "procedures",
            "Число операций за 30 дней",
            (1, "Одна"),
            (2, "Две"),
            (4, "Больше двух"),
            block=OPERATIVE.key,
        ),
        score_item(
            "blood_loss",
            "Кровопотеря, мл",
            (1, "100 и меньше"),
            (2, "101–500"),
            (4, "501–999"),
            (8, "1000 и больше"),
            block=OPERATIVE.key,
        ),
        score_item(
            "soiling",
            "Содержимое брюшной полости",
            (1, "Нет"),
            (2, "Серозная жидкость"),
            (4, "Местный гной"),
            (8, "Свободное кишечное содержимое, гной или кровь"),
            block=OPERATIVE.key,
        ),
        score_item(
            "malignancy",
            "Злокачественное новообразование",
            (1, "Нет"),
            (2, "Только первичная опухоль"),
            (4, "Метастазы в лимфоузлы"),
            (8, "Отдалённые метастазы"),
            block=OPERATIVE.key,
        ),
        score_item(
            "urgency",
            "Срочность операции",
            (1, "Плановая"),
            (2, "Срочная, в течение 24 часов после поступления"),
            (4, "Экстренная с реанимацией или возможной отсрочкой больше 2 часов"),
            (8, "Экстренная, немедленно, меньше 2 часов"),
            block=OPERATIVE.key,
        ),
    ),
    bands=(),
    notes=(
        "Шкала для аудита и разговора о риске: она прогнозирует летальность "
        "по группе похожих операций и не заменяет клиническую оценку.",
        "Операционную часть заполняют по ходу операции: объём, кровопотеря, "
        "содержимое брюшной полости.",
    ),
)


def _block_max(scale: Scale, block: str) -> int:
    """Максимум баллов одной части шкалы (88 у физиологической, 44 у операционной)."""
    return sum(max(item.points) for item in scale.items if item.block == block)


def possum_mortality(physiological: int, operative: int) -> float:
    """Прогноз летальности P-POSSUM в процентах (уравнение Portsmouth)."""
    intercept, k_physiological, k_operative = POSSUM_MORTALITY
    logit = (
        intercept
        + k_physiological * physiological
        + k_operative * operative
    )
    return 100.0 / (1.0 + math.exp(-logit))


def percent(value: float) -> str:
    """Процент по-русски: запятая и один знак после неё."""
    if value < 0.1:
        return "меньше 0,1"
    return f"{value:.1f}".replace(".", ",")


def possum_result(scale: Scale, points: Mapping[str, int]) -> str:
    """Результат P-POSSUM строкой: летальность и две оценки, из которых она собрана."""
    physiological = points[PHYSIOLOGICAL.key]
    operative = points[OPERATIVE.key]
    if physiological == 0 and operative == 0:
        return "пункты не заполнены — прогноза нет"
    risk = percent(possum_mortality(physiological, operative))
    return (
        f"летальность {risk}% — физиологическая оценка "
        f"{physiological} из {_block_max(scale, PHYSIOLOGICAL.key)}, "
        f"операционная {operative} из {_block_max(scale, OPERATIVE.key)}"
    )


#: Шкалы в том порядке, в котором они показываются и считаются.
SCALES: tuple[Scale, ...] = (STOP_BANG, APFEL, ALDRETE, NU_DESC, P_POSSUM)

#: Шкала по ключу — для формы и тестов.
SCALE_BY_KEY: dict[str, Scale] = {scale.key: scale for scale in SCALES}


@dataclass(frozen=True)
class RenderedItem:
    """Пункт на странице: что показать, что отмечено и сколько он дал."""

    item: Item
    value: int | None
    points: int


@dataclass(frozen=True)
class RenderedGroup:
    """Часть шкалы с готовой суммой. У обычной шкалы часть одна и без названия."""

    label: str
    items: tuple[RenderedItem, ...]
    points: int
    maximum: int


@dataclass(frozen=True)
class RenderedScale:
    """Шкала на странице: её пункты, части и готовый результат словами."""

    scale: Scale
    items: tuple[RenderedItem, ...]
    points: int
    result: str
    groups: tuple[RenderedGroup, ...] = ()


def selected_keys(values: Sequence[str]) -> tuple[str, ...]:
    """Выбранные шкалы в каноническом порядке; неизвестные ключи отброшены."""
    wanted = set(values)
    return tuple(scale.key for scale in SCALES if scale.key in wanted)


def _answer_of(text: str | None, item: Item) -> int | None:
    """Значение варианта ответа; None — пусто или чужое значение."""
    if text is None or text == "":
        return None
    try:
        value = int(text)
    except ValueError:
        return None
    if any(option.value == value for option in item.options):
        return value
    return None


def answer(item: Item, raw: Mapping[str, str]) -> int | None:
    """Ответ пункта из формы; None — не заполнено (считается нулём).

    Общий пункт («Пол») читается из своего поля, а если оно пусто — из
    остальных полей той же группы: на странице поле одно, а питает оно обе
    шкалы (ТЗ §4).
    """
    own = item.field or item.key
    value = _answer_of(raw.get(own), item)
    if value is not None or not item.shared:
        return value
    for name in SHARED_FIELDS.get(item.key, ()):
        if name == own:
            continue
        value = _answer_of(raw.get(name), item)
        if value is not None:
            return value
    return None


def points_for(item: Item, value: int | None) -> int:
    """Баллы пункта за ответ; незаполненный или чужой ответ — ноль."""
    if value is None:
        return 0
    for option, points in zip(item.options, item.points):
        if option.value == value:
            return points
    return 0


def zone(scale: Scale, points: int) -> str:
    """Что означают баллы: первая зона, в которую они попадают."""
    for band in scale.bands:
        if points <= band.top:
            return band.label
    return scale.bands[-1].label


def plan(
    keys: Sequence[str], raw: Mapping[str, str]
) -> tuple[RenderedScale, ...]:
    """Разложить выбранные шкалы для страницы: пункты, баллы и результат.

    Общий пункт («Пол») показан в каждой шкале, которой он нужен, но ответ
    берётся из одного поля: введённое в одной шкале читает и вторая (ТЗ §4).
    """
    rendered: list[RenderedScale] = []
    for key in selected_keys(keys):
        scale = SCALE_BY_KEY[key]
        items: list[RenderedItem] = []
        total = 0
        parts: dict[str, int] = {block.key: 0 for block in scale.blocks}
        for item in scale.items:
            value = answer(item, raw)
            points = points_for(item, value)
            items.append(RenderedItem(item, value, points))
            total += points
            if item.block:
                parts[item.block] += points
        if scale.kind == "possum":
            result = possum_result(scale, parts)
        else:
            result = f"{total} из {scale.max_points} — {zone(scale, total)}"
        groups = tuple(
            RenderedGroup(
                label=block.label,
                items=tuple(ri for ri in items if ri.item.block == block.key),
                points=parts[block.key],
                maximum=_block_max(scale, block.key),
            )
            for block in scale.blocks
        ) or (RenderedGroup("", tuple(items), total, scale.max_points),)
        rendered.append(
            RenderedScale(
                scale=scale,
                items=tuple(items),
                points=total,
                result=result,
                groups=groups,
            )
        )
    return tuple(rendered)


# ── весовые расчёты для дозирования (ИМТ, ИВТ, ТВТ) ──────────────────
#
# Шкалы выше считают баллы по пунктам. Вес считается иначе: три числовых поля
# и формулы, в которых важен каждый знак. Поэтому это отдельный калькулятор на
# той же странице, а не шкала с пунктами: у него нет ни вариантов ответа, ни
# порогов, и его результат — числа, а не зона риска.

#: Пол в весовых формулах: значение поля формы и подпись для человека.
WEIGHT_SEXES: tuple[tuple[str, str], ...] = (("m", "Мужской"), ("w", "Женский"))

#: Пределы ввода — защита от опечатки, а не клинический критерий.
HEIGHT_LIMITS: tuple[float, float] = (100.0, 250.0)
WEIGHT_LIMITS: tuple[float, float] = (20.0, 400.0)

#: Формулы показываются рядом с числами: врач должен видеть, что посчитано.
BMI_FORMULA = "ИМТ = вес (кг) / рост² (м)"
IBW_FORMULA = "ИВТ = рост (см) − 100 для мужчин, рост (см) − 105 для женщин"
LEAN_FORMULAS: dict[str, str] = {
    "janmahasatian": (
        "ТВТ = 9270 × вес / (6680 + 216 × ИМТ) — мужчины; "
        "9270 × вес / (8780 + 244 × ИМТ) — женщины"
    ),
    "james": (
        "ТВТ = 1,1 × вес − 128 × (вес / рост, см)² — мужчины; "
        "1,07 × вес − 148 × (вес / рост, см)² — женщины"
    ),
}

#: Источники: у каждой строки свой, чтобы рядом с числом было чем проверить.
WEIGHT_SOURCES: dict[str, str] = {
    "bmi": "ФАР, «Периоперационное ведение пациентов с сопутствующим морбидным ожирением» (2021)",
    "ibw": "Там же — формула идеального веса тела",
    "janmahasatian": "Janmahasatian et al., 2005 — тощая масса тела по ИМТ",
    "james": "James, 1976 — запасная формула тощей массы тела",
}


def body_mass_index(weight_kg: float, height_cm: float) -> float:
    """ИМТ: вес в килограммах на квадрат роста в метрах."""
    height_m = height_cm / 100.0
    return weight_kg / (height_m * height_m)


def ideal_weight(sex: str, height_cm: float) -> float:
    """ИВТ по росту: мужчины — рост минус 100, женщины — минус 105."""
    return height_cm - (100.0 if sex == "m" else 105.0)


def lean_weight_janmahasatian(sex: str, weight_kg: float, bmi: float) -> float:
    """ТВТ по Janmahasatian: рабочая формула, считается от ИМТ."""
    intercept, slope = (6680.0, 216.0) if sex == "m" else (8780.0, 244.0)
    return 9270.0 * weight_kg / (intercept + slope * bmi)


def lean_weight_james(sex: str, weight_kg: float, height_cm: float) -> float:
    """ТВТ по Джеймсу: запасная формула.

    Рост здесь в САНТИМЕТРАХ — так она и опубликована. Если подставить метры,
    второе слагаемое вырастает в 10 000 раз: для 180 см и 130 кг получается
    −667 511 кг вместо 76 кг.
    """
    factor, subtract = (1.1, 128.0) if sex == "m" else (1.07, 148.0)
    return factor * weight_kg - subtract * (weight_kg / height_cm) ** 2


def lean_weight(
    sex: str, weight_kg: float, height_cm: float, bmi: float
) -> tuple[float, str]:
    """ТВТ и ключ формулы, по которой он получен.

    Рабочая формула — Janmahasatian. Запасная (Джеймс) включается тогда, когда
    первая даёт нефизиологичное число: ноль, минус или больше фактического веса
    (так бывает у очень низкого ИМТ). Выбор формулы виден в результате, поэтому
    подмена не остаётся незамеченной.
    """
    value = lean_weight_janmahasatian(sex, weight_kg, bmi)
    if 0.0 < value < weight_kg:
        return value, "janmahasatian"
    return lean_weight_james(sex, weight_kg, height_cm), "james"


def _decimal(text: str | None) -> float | None:
    """Число из поля формы: запятая и точка равноправны, пусто — None."""
    if text is None:
        return None
    text = text.strip().replace(",", ".")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _one_decimal(value: float) -> str:
    """Число по-русски: запятая и один знак после неё (как проценты P-POSSUM)."""
    return f"{value:.1f}".replace(".", ",")


@dataclass(frozen=True)
class WeightRow:
    """Строка результата: показатель, число с единицей, формула и источник."""

    title: str
    value: str
    formula: str
    source: str


@dataclass(frozen=True)
class WeightPanel:
    """Калькулятор веса на странице: что ввели, что вышло и что не так.

    Пустое поле не ошибка: страница открыта впервые — считать нечего, но и
    ругаться не на что. Ошибка появляется только на неверный ввод.
    """

    sex: str = ""
    height: str = ""
    weight: str = ""
    rows: tuple[WeightRow, ...] = ()
    errors: tuple[str, ...] = ()
    reported: bool = False


def weight_panel(raw: Mapping[str, str]) -> WeightPanel:
    """Посчитать ИМТ, ИВТ и ТВТ по полям формы (ТЗ-шкалы, раздел о весе).

    ИМТ и ТВТ считаются от НЕокруглённых значений, округляется только вывод:
    иначе округление уезжает во второе число. Контрольный пример из методички —
    мужчина 180 см, 130 кг: ИМТ 40,1; ИВТ 80,0 кг; ТВТ 78,5 кг.
    """
    sex = raw.get("weight_sex", "")
    height_text = raw.get("height_cm", "")
    weight_text = raw.get("weight_kg", "")
    height_cm = _decimal(height_text)
    weight_kg = _decimal(weight_text)
    if sex not in {"m", "w"} and not height_text and not weight_text:
        return WeightPanel(sex=sex, height=height_text, weight=weight_text)

    errors: list[str] = []
    if sex not in {"m", "w"}:
        errors.append("Укажите пол: от него зависят формулы ИВТ и ТВТ.")
    if height_cm is None:
        errors.append("Рост: введите число в сантиметрах.")
    elif not HEIGHT_LIMITS[0] <= height_cm <= HEIGHT_LIMITS[1]:
        errors.append(
            f"Рост: допустимо от {HEIGHT_LIMITS[0]:.0f} до {HEIGHT_LIMITS[1]:.0f} см — "
            "проверьте, что введены сантиметры, а не метры."
        )
    if weight_kg is None:
        errors.append("Вес: введите фактический вес в килограммах.")
    elif not WEIGHT_LIMITS[0] <= weight_kg <= WEIGHT_LIMITS[1]:
        errors.append(
            f"Вес: допустимо от {WEIGHT_LIMITS[0]:.0f} до {WEIGHT_LIMITS[1]:.0f} кг."
        )
    panel = WeightPanel(
        sex=sex, height=height_text, weight=weight_text, errors=tuple(errors), reported=True
    )
    if errors:
        return panel

    bmi = body_mass_index(weight_kg, height_cm)
    lean, lean_key = lean_weight(sex, weight_kg, height_cm, bmi)
    rows = (
        WeightRow(
            title="ИМТ",
            value=f"{_one_decimal(bmi)} кг/м²",
            formula=BMI_FORMULA,
            source=WEIGHT_SOURCES["bmi"],
        ),
        WeightRow(
            title="ИВТ, идеальный вес тела",
            value=f"{_one_decimal(ideal_weight(sex, height_cm))} кг",
            formula=IBW_FORMULA,
            source=WEIGHT_SOURCES["ibw"],
        ),
        WeightRow(
            title="ТВТ, тощий вес тела",
            value=f"{_one_decimal(lean)} кг",
            formula=LEAN_FORMULAS[lean_key],
            source=WEIGHT_SOURCES[lean_key],
        ),
    )
    return WeightPanel(
        sex=sex,
        height=height_text,
        weight=weight_text,
        rows=rows,
        reported=True,
    )
