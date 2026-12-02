"""Тесты раздела «Шкалы»: расчёт, границы порогов, доступ (ТЗ-шкалы, ADR-0028).

Контракт — поведение: балл и подпись зоны на границах (2/3, 8/9, 1/2), одно
поле «Пол» на две шкалы, и раздел, который ничего не хранит.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import docapp.web
from docapp.auth.passwords import hash_password
from docapp.domain.employee import DOCTOR, EDITOR, HEAD, HEAD_NURSE, NURSE, Employee
from docapp.modules import MODULES
from docapp.people.store import SqliteEmployeeStore
from docapp.scales import calc
from docapp.web.app import create_app
from factories import make_db

#: Сотрудники для сценариев: (логин, пароль, роль, фамилия).
PEOPLE = (
    ("doc", "doc_pass", DOCTOR, "Врач"),
    ("eds", "eds_pass", EDITOR, "Редактор"),
    ("zav", "zav_pass", HEAD, "Заведующий"),
    ("nurse", "nurse_pass", NURSE, "Сестра"),
    ("headn", "headn_pass", HEAD_NURSE, "Старшая"),
)


@pytest.fixture()
def client(tmp_path):
    """Приложение целиком: вход нужен, чтобы проверить доступ к разделу."""
    db = make_db(tmp_path)
    with SqliteEmployeeStore(db) as store:
        for login, password, role, last_name in PEOPLE:
            store.add(
                Employee(
                    last_name=last_name,
                    first_name="Тест",
                    role=role,
                    login=login,
                    password_hash=hash_password(password),
                )
            )
    app = create_app(db_path=db, secret="test", modules=MODULES)
    with TestClient(app) as test_client:
        yield test_client


def _login(client, login="doc", password="doc_pass") -> None:
    response = client.post(
        "/login", data={"login": login, "password": password}, follow_redirects=False
    )
    assert response.status_code == 303


def _result(key: str, answers: dict[str, int]) -> str:
    """Результат шкалы строкой — так, как его увидит врач."""
    raw = {field: str(value) for field, value in answers.items()}
    (rendered,) = calc.plan((key,), raw)
    return rendered.result


class TestScalesDeclaration:
    """Состав раздела: шкалы из ТЗ, в объявленном порядке."""

    def test_five_scales(self):
        assert [scale.key for scale in calc.SCALES] == [
            "stop_bang",
            "apfel",
            "aldrete",
            "nu_desc",
            "p_possum",
        ]

    def test_max_points(self):
        assert {scale.key: scale.max_points for scale in calc.SCALES} == {
            "stop_bang": 8,
            "apfel": 4,
            "aldrete": 10,
            "nu_desc": 10,
            "p_possum": 132,
        }

    def test_points_go_with_options(self):
        """Баллы идут параллельно вариантам: у каждого ответа ровно свой балл."""
        for scale in calc.SCALES:
            for item in scale.items:
                assert len(item.options) == len(item.points), (scale.key, item.key)

    def test_no_scale_knows_anesthesia_or_patients(self):
        """Шов: калькулятор не знает ни записей анестезий, ни пациентов (ADR-0028)."""
        import re
        from pathlib import Path

        import docapp.scales

        root = Path(docapp.scales.__file__).parent
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            assert not re.search(r"\banesthesia\b|\bpatient", text), path.name


class TestStopBang:
    @pytest.mark.parametrize(
        "answers,expected",
        [
            ({}, "0 из 8 — низкий риск СОАС"),
            ({"snore": 1, "tired": 1}, "2 из 8 — низкий риск СОАС"),
            ({"snore": 1, "tired": 1, "apnea": 1}, "3 из 8 — промежуточный риск СОАС"),
            (
                {"snore": 1, "tired": 1, "apnea": 1, "pressure": 1},
                "4 из 8 — промежуточный риск СОАС",
            ),
            (
                {"snore": 1, "tired": 1, "apnea": 1, "pressure": 1, "bmi": 1},
                "5 из 8 — высокий риск СОАС",
            ),
            # мужской пол — это отдельный пункт шкалы, а не общая справка
            ({"sex": 0}, "1 из 8 — низкий риск СОАС"),
        ],
    )
    def test_bands(self, answers, expected):
        assert _result("stop_bang", answers) == expected

    def test_all_eight(self):
        answers = {item.key: 1 for item in calc.STOP_BANG.items}
        answers["sex"] = 0  # мужской пол даёт балл STOP-BANG
        assert _result("stop_bang", answers) == "8 из 8 — высокий риск СОАС"


class TestApfel:
    @pytest.mark.parametrize(
        "answers,expected",
        [
            ({}, "0 из 4 — риск ПОТР около 10%"),
            ({"sex": 1}, "1 из 4 — риск ПОТР около 21%"),
            ({"sex": 1, "non_smoker": 1}, "2 из 4 — риск ПОТР около 39%"),
            (
                {"sex": 1, "non_smoker": 1, "history": 1},
                "3 из 4 — риск ПОТР около 61%",
            ),
            (
                {"sex": 1, "non_smoker": 1, "history": 1, "opioids": 1},
                "4 из 4 — риск ПОТР около 79%",
            ),
        ],
    )
    def test_bands(self, answers, expected):
        assert _result("apfel", answers) == expected

    def test_male_sex_gives_nothing(self):
        """В Apfel балл даёт женский пол: общий «Пол» в двух шкалах читается розно."""
        assert _result("apfel", {"sex": 0}) == "0 из 4 — риск ПОТР около 10%"


class TestAldrete:
    @pytest.mark.parametrize(
        "answers,expected",
        [
            ({}, "0 из 10 — не готова к переводу"),
            (
                {
                    "activity": 2,
                    "breathing": 2,
                    "circulation": 2,
                    "consciousness": 2,
                    "saturation": 0,
                },
                "8 из 10 — не готова к переводу",
            ),
            (
                {
                    "activity": 2,
                    "breathing": 2,
                    "circulation": 2,
                    "consciousness": 2,
                    "saturation": 1,
                },
                "9 из 10 — готовность к переводу в отделение",
            ),
            (
                {
                    "activity": 2,
                    "breathing": 2,
                    "circulation": 2,
                    "consciousness": 2,
                    "saturation": 2,
                },
                "10 из 10 — готовность к переводу в отделение",
            ),
        ],
    )
    def test_bands(self, answers, expected):
        assert _result("aldrete", answers) == expected


class TestNuDesc:
    @pytest.mark.parametrize(
        "answers,expected",
        [
            ({}, "0 из 10 — отрицательный скрининг"),
            ({"disorientation": 1}, "1 из 10 — отрицательный скрининг"),
            ({"disorientation": 2}, "2 из 10 — положительный скрининг"),
            ({"retardation": 2}, "2 из 10 — положительный скрининг"),
        ],
    )
    def test_bands(self, answers, expected):
        assert _result("nu_desc", answers) == expected


class TestPPossum:
    """P-POSSUM: сетка 1/2/4/8, две суммы и уравнение Portsmouth."""

    def answers(self, physiological: int = 12, operative: int = 6) -> dict[str, str]:
        """Ответы, дающие заданные суммы: минимальные варианты, затем добираем.

        Добираем старшими допустимыми вариантами: значения берутся только из
        сетки самого пункта, иначе ответ не пройдёт разбор формы.
        """
        scale = calc.P_POSSUM
        result: dict[str, int] = {}
        for block, target in (
            (calc.PHYSIOLOGICAL, physiological),
            (calc.OPERATIVE, operative),
        ):
            items = [item for item in scale.items if item.block == block.key]
            for item in items:
                result[item.key] = 1
            rest = target - len(items)
            for item in items:
                if rest <= 0:
                    break
                pick = next(
                    points for points in sorted(item.points, reverse=True)
                    if points - 1 <= rest
                )
                result[item.key] = pick
                rest -= pick - 1
            assert rest == 0, (block.key, target)
        return {key: str(value) for key, value in result.items()}

    def test_grid_and_ranges(self):
        """12 физиологических (12–88) и 6 операционных (6–44) — как в POSSUM."""
        scale = calc.P_POSSUM
        physiological = [i for i in scale.items if i.block == calc.PHYSIOLOGICAL.key]
        operative = [i for i in scale.items if i.block == calc.OPERATIVE.key]
        assert len(physiological) == 12
        assert len(operative) == 6
        assert sum(min(i.points) for i in physiological) == 12
        assert sum(min(i.points) for i in operative) == 6
        assert calc._block_max(scale, calc.PHYSIOLOGICAL.key) == 88
        assert calc._block_max(scale, calc.OPERATIVE.key) == 44

    def test_scores_are_possum_tiers(self):
        """Вариант ответа и есть его балл, и баллы только из сетки 1/2/4/8."""
        for item in calc.P_POSSUM.items:
            assert set(item.points) <= {1, 2, 4, 8}, item.key
            assert [option.value for option in item.options] == list(item.points), item.key
        ecg = next(i for i in calc.P_POSSUM.items if i.key == "ecg")
        assert 2 not in ecg.points  # у ЭКГ нет «двоечного» варианта

    def test_mortality_equation(self):
        """Тот же расчёт, что даёт уравнение Portsmouth."""
        assert calc.possum_mortality(12, 6) == pytest.approx(0.2228, abs=1e-4)
        assert calc.possum_mortality(19, 13) == pytest.approx(2.1140, abs=1e-3)
        assert calc.possum_mortality(30, 20) == pytest.approx(29.1316, abs=1e-3)
        assert calc.possum_mortality(88, 44) == pytest.approx(100.0, abs=1e-3)

    def test_minimum_and_maximum(self):
        (lowest,) = calc.plan(("p_possum",), self.answers(12, 6))
        assert lowest.result == (
            "летальность 0,2% — физиологическая оценка 12 из 88, "
            "операционная 6 из 44"
        )
        (highest,) = calc.plan(("p_possum",), self.answers(88, 44))
        assert highest.result.startswith("летальность 100,0%")
        assert highest.points == 132

    def test_risk_grows_with_every_point(self):
        """Больше баллов — выше прогноз летальности, нигде не ступенькой вниз."""
        previous = 0.0
        for step in range(0, 21):
            risk = calc.possum_mortality(12 + step, 6 + step // 2)
            assert risk >= previous
            previous = risk

    def test_block_sums_are_counted_apart(self):
        (rendered,) = calc.plan(("p_possum",), self.answers(30, 20))
        labels = [group.label for group in rendered.groups]
        assert labels == ["Физиологическая оценка", "Операционная оценка"]
        assert [group.points for group in rendered.groups] == [30, 20]
        assert [group.maximum for group in rendered.groups] == [88, 44]
        assert [len(group.items) for group in rendered.groups] == [12, 6]

    def test_empty_calculation_says_so(self):
        """Пустая форма — не «нулевая летальность», а «считать нечего»."""
        (rendered,) = calc.plan(("p_possum",), {})
        assert rendered.result == "пункты не заполнены — прогноза нет"

    def test_foreign_value_is_ignored(self):
        (rendered,) = calc.plan(("p_possum",), {"age": "3"})
        assert rendered.points == 0

    def test_page_shows_both_parts(self, client):
        _login(client)
        response = client.post("/scales", data={"scales": "p_possum", **self.answers(30, 20)})
        assert response.status_code == 200
        assert "P-POSSUM" in response.text
        assert "Физиологическая оценка" in response.text
        assert "Операционная оценка" in response.text
        assert "летальность 29,1%" in response.text


class TestAnswers:
    def test_empty_answers_count_as_zero(self):
        """Незаполненный пункт — ноль, а не «неизвестно» (ТЗ §4)."""
        (rendered,) = calc.plan(("aldrete",), {})
        assert rendered.points == 0

    def test_unknown_value_is_ignored(self):
        (rendered,) = calc.plan(("stop_bang",), {"snore": "7"})
        assert rendered.points == 0

    def test_unknown_scale_key_is_dropped(self):
        assert calc.plan(("bogus",), {}) == ()

    def test_order_follows_declaration(self):
        """Порядок шкал на странице — объявленный, как бы ни пришли ключи."""
        rendered = calc.plan(("nu_desc", "stop_bang"), {})
        assert [item.scale.key for item in rendered] == ["stop_bang", "nu_desc"]


class TestPage:
    def test_page_requires_login(self, client):
        response = client.get("/scales", follow_redirects=False)
        assert response.status_code == 303
        assert response.headers["location"] == "/login"

    @pytest.mark.parametrize(
        "login,password",
        [("doc", "doc_pass"), ("eds", "eds_pass"), ("zav", "zav_pass")],
    )
    def test_allowed_roles(self, client, login, password):
        """Врач, редактор и заведующий — все трое работают с пациентами (уточнение 24.10.2026)."""
        _login(client, login, password)
        response = client.get("/scales")
        assert response.status_code == 200
        for title in ("STOP-BANG", "Apfel", "Aldrete", "Nu-DESC"):
            assert title in response.text

    @pytest.mark.parametrize(
        "login,password", [("nurse", "nurse_pass"), ("headn", "headn_pass")]
    )
    def test_nurse_and_head_nurse_denied(self, client, login, password):
        _login(client, login, password)
        assert client.get("/scales").status_code == 403

    @pytest.mark.parametrize(
        "login,password",
        [("doc", "doc_pass"), ("eds", "eds_pass"), ("zav", "zav_pass")],
    )
    def test_menu_item_visible(self, client, login, password):
        _login(client, login, password)
        assert "Шкалы" in client.get("/").text

    @pytest.mark.parametrize(
        "login,password", [("nurse", "nurse_pass"), ("headn", "headn_pass")]
    )
    def test_menu_item_hidden(self, client, login, password):
        _login(client, login, password)
        assert "Шкалы" not in client.get("/").text

    def test_post_shows_fields_and_result(self, client):
        _login(client)
        response = client.post(
            "/scales",
            data={"scales": "stop_bang", "snore": "1", "tired": "1", "apnea": "1"},
        )
        assert response.status_code == 200
        assert 'name="snore"' in response.text
        assert "3 из 8 — промежуточный риск СОАС" in response.text

    def test_post_keeps_answers(self, client):
        """После пересчёта введённое не теряется (ТЗ §4)."""
        _login(client)
        response = client.post("/scales", data={"scales": "stop_bang", "snore": "1"})
        assert 'name="snore" value="1" checked' in response.text

    def test_sex_is_asked_once_for_two_scales(self, client):
        """Одно поле «Пол» питает STOP-BANG и Apfel (ТЗ §4)."""
        _login(client)
        response = client.post(
            "/scales", data={"scales": ["stop_bang", "apfel"], "sex": "1"}
        )
        assert response.status_code == 200
        # женщина: 0 баллов STOP-BANG, 1 балл Apfel — из одного ответа
        assert "0 из 8 — низкий риск СОАС" in response.text
        assert "1 из 4 — риск ПОТР около 21%" in response.text

    def test_sex_group_is_hidden_by_css_not_removed(self):
        """Пункты рисуются у всех шкал сразу, поэтому второе поле «Пол» прячет CSS."""
        css = (
            Path(docapp.web.__file__).resolve().parent / "static" / "scales.css"
        ).read_text(encoding="utf-8")
        assert ":has(#pick-stop_bang:checked) .scales-field-sex_apfel" in css

    def test_sex_answer_crosses_scales(self):
        """Ответ из поля одной шкалы читает и вторая — в любую сторону."""
        assert calc.plan(("stop_bang",), {"sex_apfel": "0"})[0].points == 1
        assert calc.plan(("apfel",), {"sex": "1"})[0].points == 1
        assert calc.plan(("apfel",), {"sex_apfel": "0", "sex": "1"})[0].points == 0

    def test_post_without_selection_hints(self, client):
        _login(client)
        response = client.post("/scales", data={})
        assert response.status_code == 200
        assert "Отметьте шкалу" in response.text

    def test_points_are_in_the_page_before_any_submit(self, client):
        """Пункты уже в разметке: галочка показывает их без запроса к серверу."""
        _login(client)
        response = client.get("/scales")
        assert 'name="snore"' in response.text
        assert 'id="pick-stop_bang"' in response.text
        assert "Показать пункты" not in response.text

    def test_body_shown_only_for_checked_scale(self):
        """Правило показа: соседний селектор отмеченной галочки, без JS."""
        css = (
            Path(docapp.web.__file__).resolve().parent / "static" / "scales.css"
        ).read_text(encoding="utf-8")
        assert ".scales-toggle:checked ~ .scales-body" in css

    def test_reset_link_present(self, client):
        _login(client)
        response = client.get("/scales")
        assert 'href="/scales"' in response.text
        assert "Сбросить" in response.text


class TestWeights:
    """Весовые расчёты: ИМТ, ИВТ, ТВТ (ТЗ-шкалы, раздел о весе).

    Контрольные числа взяты из методички ФАР и посчитаны вручную: мужчина
    180 см, 130 кг — ИМТ 40,1; ИВТ 80,0 кг; ТВТ 78,5 кг.
    """

    @staticmethod
    def _panel(sex: str, height: str, weight: str) -> calc.WeightPanel:
        return calc.weight_panel(
            {"weight_sex": sex, "height_cm": height, "weight_kg": weight}
        )

    @staticmethod
    def _values(panel: calc.WeightPanel) -> list[str]:
        return [row.value for row in panel.rows]

    def test_control_example_man_180_130(self):
        """Мужчина 180 см, 130 кг: ИМТ 40,1; ИВТ 80,0 кг; ТВТ 78,5 кг."""
        panel = self._panel("m", "180", "130")
        assert panel.errors == ()
        assert self._values(panel) == ["40,1 кг/м²", "80,0 кг", "78,5 кг"]

    def test_woman_165_90(self):
        """Женщина 165 см, 90 кг: ИВТ по своей формуле (−105), ТВТ по женской."""
        panel = self._panel("w", "165", "90")
        assert self._values(panel) == ["33,1 кг/м²", "60,0 кг", "49,5 кг"]

    def test_janmahasatian_coefficients_by_sex(self):
        """Коэффициенты 216/6680 у мужчин и 244/8780 у женщин видны в формуле."""
        man = self._panel("m", "180", "130").rows[2]
        woman = self._panel("w", "165", "90").rows[2]
        assert "6680 + 216" in man.formula
        assert "8780 + 244" in woman.formula
        assert "Janmahasatian" in man.source

    def test_bmi_and_lean_use_unrounded_bmi(self):
        """ТВТ считается от неокруглённого ИМТ — иначе второе число уезжает."""
        raw = calc.body_mass_index(130.0, 180.0)
        assert round(raw, 4) == 40.1235
        assert self._panel("m", "180", "130").rows[2].value == "78,5 кг"

    def test_james_falls_back_when_lean_weight_is_not_physiological(self):
        """Мужчина 130 см, 20 кг: Janmahasatian даёт больше веса — работает Джеймс."""
        panel = self._panel("m", "130", "20")
        assert panel.rows[2].value == "19,0 кг"
        assert "Джеймса" in panel.rows[2].formula or "1,1 ×" in panel.rows[2].formula
        assert "James" in panel.rows[2].source

    def test_james_uses_centimetres_not_metres(self):
        """Рост в формуле Джеймса — сантиметры: с метрами вышло бы −667 511 кг."""
        assert round(calc.lean_weight_james("m", 130.0, 180.0), 1) == 76.2
        assert round(calc.lean_weight_james("w", 90.0, 165.0), 1) == 52.3

    def test_empty_form_is_silent(self):
        """Пустая форма — не ошибка: считать нечего, ругаться не на что."""
        panel = calc.weight_panel({})
        assert (panel.errors, panel.rows, panel.reported) == ((), (), False)

    def test_metres_instead_of_centimetres_is_explained(self):
        """Рост 1.8 вместо 180 — понятная подсказка, а не «неверный ввод»."""
        panel = self._panel("m", "1.8", "130")
        assert panel.rows == ()
        assert any("сантиметры" in error for error in panel.errors)

    def test_missing_sex_and_fields_are_reported(self):
        """Заполнили частично — говорим, чего не хватает; пустая форма молчит."""
        no_sex = self._panel("", "180", "130")
        assert no_sex.rows == ()
        assert len(no_sex.errors) == 1 and "пол" in no_sex.errors[0]

        no_numbers = self._panel("m", "", "")
        assert no_numbers.rows == ()
        assert len(no_numbers.errors) == 2

    def test_comma_and_dot_are_both_accepted(self):
        """Запятая как десятичный разделитель — привычный ввод в русской раскладке."""
        assert self._panel("m", "180,5", "95,5").rows[0].value == "29,3 кг/м²"
        assert self._panel("m", "180.5", "95.5").rows[0].value == "29,3 кг/м²"

    def test_out_of_range_weight_is_reported(self):
        panel = self._panel("m", "180", "900")
        assert panel.rows == ()
        assert any("Вес" in error for error in panel.errors)

    def test_page_shows_calculator_and_keeps_input(self, client):
        _login(client)
        response = client.post(
            "/scales",
            data={"weight_sex": "m", "height_cm": "180", "weight_kg": "130"},
        )
        assert response.status_code == 200
        assert "Вес и дозирование при ожирении" in response.text
        assert "78,5 кг" in response.text
        assert "Janmahasatian" in response.text
        assert 'value="180"' in response.text

    def test_weights_do_not_touch_scales(self, client):
        """Калькулятор веса и клинические шкалы считаются на одной странице."""
        _login(client)
        response = client.post(
            "/scales",
            data={
                "scales": "stop_bang",
                "weight_sex": "m",
                "height_cm": "180",
                "weight_kg": "130",
                "snore": "1",
            },
        )
        assert response.status_code == 200
        assert "78,5 кг" in response.text
        assert "1 из 8" in response.text or "низкий риск" in response.text
