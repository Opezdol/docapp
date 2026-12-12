"""Сервис модуля `needs` («Потребности»): бизнес-правила поверх хранилища и каталога.

Слой между SQLite-хранилищем (store.py) и HTTP-роутером (T6): проверка прав,
правила правок из ТЗ F4/F9, снимки unit/grp из каталога в строки заявок,
доска старшей, закрытие/переоткрытие недель с предупреждением
о неотправленных точках (ТЗ F6/A2).

Статусы заявки и недели описаны таблицей переходов (needs/statuses.py, общий
механизм core/statuses, ADR-0018), неделя считается общим механизмом периода
(core/period): своих `monday_of_week` и кортежа ролей здесь больше нет.

Ошибки прав и закрытой недели бросаются исключениями-подклассами ValueError;
роутер (T6) транслирует их в HTTP 403 (NeedsForbidden) и 409 (NeedsClosed).
"""

from docapp.core import access, period
from docapp.domain.employee import NURSE
from docapp.needs import statuses
from docapp.needs.catalog import (
    CATEGORY_MEDICAMENTS,
    CATEGORY_SOLUTIONS,
    SOLUTIONS_GROUP,
    category_of,
)
from docapp.needs.catalog_store import SqliteCatalog
from docapp.needs.store import SqliteNeedsStore

class NeedsForbidden(ValueError):
    """Нет прав на операцию (роутер отвечает 403)."""


class NeedsClosed(ValueError):
    """Неделя/база закрыта — правки и отправка запрещены (роутер отвечает 409)."""


class NeedsService:
    """Бизнес-правила модуля `needs` («Потребности»).

    store — SQLite-хранилище (SqliteNeedsStore), catalog — каталог расходки
    из БД (SqliteCatalog, ADR-0019).
    Сервис ничего не знает про HTTP: доступность по ролям — исключениями.
    """

    def __init__(self, store: SqliteNeedsStore, catalog: SqliteCatalog) -> None:
        self._store = store
        self._catalog = catalog

    # ── внутренние помощники ──────────────────────────────────────────

    def _snapshot_lines(self, lines: list[dict]) -> list[dict]:
        """Снимки строк: unit и grp из каталога по item (ТЗ: отчёты по снимкам).

        unit берётся из unit_of, группа — поиском позиции в all_items().
        Препарат, отсутствующий в каталоге, не роняет сервис: unit='' и grp=''.
        """
        items_by_name = {item.name: item for item in self._catalog.all_items()}
        snapshots: list[dict] = []
        for line in lines:
            name = line.get("item", "")
            catalog_item = items_by_name.get(name)
            snapshots.append(
                {
                    "item": name,
                    "unit": self._catalog.unit_of(name) if catalog_item else "",
                    "grp": catalog_item.group if catalog_item else "",
                    "qty": line.get("qty", 0),
                }
            )
        return snapshots

    def _has_full_rights(self, role: str) -> bool:
        """Полные права (доска, чужие заявки, закрытие) — из таблицы прав.

        Раньше здесь был свой кортеж ролей; теперь решение принимает
        `core/access` — единственное место, где роль связана с правами (ADR-0023).
        """
        return access.has(role, access.NEEDS_MANAGE)

    @staticmethod
    def _validate_category(category: str) -> None:
        """Раздел обязан быть одним из двух известных; иначе ValueError."""
        if category not in (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS):
            raise ValueError(f"Неизвестный раздел: {category}")

    @staticmethod
    def _validate_lines_section(category: str, snapshots: list[dict]) -> None:
        """Каждая строка (по снимку grp) должна соответствовать разделу.

        Раздел «растворы» принимает только строки группы «Растворы»,
        раздел «медикаменты» — только строки остальных групп. Несоответствие
        бросает ValueError (риск расхождения раздела и строк, ТЗ §7).
        """
        for snap in snapshots:
            grp = snap.get("grp", "")
            if category == CATEGORY_SOLUTIONS and grp != SOLUTIONS_GROUP:
                raise ValueError(
                    f"Строка «{snap['item']}» (группа «{grp or 'Без группы'}») "
                    f"не относится к разделу «Растворы»"
                )
            if category == CATEGORY_MEDICAMENTS and grp == SOLUTIONS_GROUP:
                raise ValueError(
                    f"Строка «{snap['item']}» (группа «Растворы») "
                    f"не относится к разделу «Медикаменты»"
                )

    # ── заявки ────────────────────────────────────────────────────────

    def _split_by_category(self, lines: list[dict]) -> dict[str, list[dict]]:
        """Разложить строки общей формы по разделам (ADR-0037).

        Раздел выводится из группы препарата в каталоге: «Растворы» — раздел
        растворов, остальные группы — медикаменты. Незнакомая позиция (нет в
        каталоге) идёт в медикаменты — как и раньше при пустой группе.
        """
        items_by_name = {item.name: item for item in self._catalog.all_items()}
        grouped: dict[str, list[dict]] = {}
        for line in lines:
            name = line.get("item", "")
            catalog_item = items_by_name.get(name)
            grp = catalog_item.group if catalog_item else ""
            category = category_of(grp)
            grouped.setdefault(category, []).append(
                {"item": name, "qty": line.get("qty", 0)}
            )
        return grouped

    def _ensure_editable(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> None:
        """Проверить оба запрета до записи (ADR-0038).

        Нужно общей форме: она пишет два раздела сразу, и без общей проверки
        первый раздел уже сохранился бы, а второй упал на «неделя закрыта» или
        «точку ведёт другая сестра».
        """
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — правки запрещены"
            )
        self._require_edit_right(user_id, role, base, point, category, week_start)

    def save_mixed(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        week_start: str,
        lines: list[dict],
    ) -> dict:
        """Сохранить заявку точки из общей формы: строки делятся по разделам.

        Форма у сестры одна (ADR-0037): поиск и список общие, раздел выбирать
        не нужно. Движок прежний — заявок по-прежнему две (своя у растворов и
        у медикаментов), поэтому строки раскладываются по группе препарата и
        каждая часть сохраняется своим save(). Раздел без строк не трогаем:
        пустая отправленная заявка попала бы в отчёт.
        """
        grouped = self._split_by_category(lines)
        categories = [
            category
            for category in (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS)
            if grouped.get(category)
        ]
        if not categories:
            raise ValueError("В заявке нет ни одной позиции")
        for category in categories:
            self._ensure_editable(user_id, role, base, point, category, week_start)
        saved: dict[str, dict | None] = {
            CATEGORY_SOLUTIONS: None,
            CATEGORY_MEDICAMENTS: None,
        }
        for category in categories:
            saved[category] = self.save(
                user_id, role, base, point, category, week_start,
                grouped[category], consume_open=False,
            )
        # Кто сохранил — тот и «забрал» точку: отметка старшей снимается, и
        # дальше её правит автор (ADR-0038).
        self._store.close_open_point(base, point, week_start)
        return saved

    def submit_mixed(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        week_start: str,
        lines: list[dict],
    ) -> dict:
        """Сохранить и отправить заявку точки целиком (ADR-0039).

        Отправка закрывает точку по ОБОИМ разделам: раздел, в котором ничего
        не выбрано, отправляется пустым. Иначе он висит «не отправлено», точка
        остаётся доступной для дополнения, и сестра видит путаницу «выбрать
        можно всё, а правится только один раздел». Разделение на растворы и
        медикаменты нужно отчёту, а не сестре.

        Возвращает {requests: {раздел: заявка|None}, warnings: [...]} — строки
        с нулевым количеством помечаются разделом, чтобы сестра видела, где
        искать позицию.
        """
        grouped = self._split_by_category(lines)
        if not grouped:
            raise ValueError("В заявке нет ни одной позиции")
        categories = (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS)
        for category in categories:
            self._ensure_editable(user_id, role, base, point, category, week_start)
        requests: dict[str, dict | None] = {
            CATEGORY_SOLUTIONS: None,
            CATEGORY_MEDICAMENTS: None,
        }
        warnings: list[str] = []
        labels = {
            CATEGORY_SOLUTIONS: "Растворы",
            CATEGORY_MEDICAMENTS: "Медикаменты",
        }
        for category in categories:
            self.save(
                user_id, role, base, point, category, week_start,
                grouped.get(category) or [], consume_open=False,
            )
            result = self.submit(
                user_id, role, base, point, category, week_start, consume_open=False
            )
            requests[category] = result["request"]
            warnings.extend(
                f"«{labels[category]}» {warning}" for warning in result["warnings"]
            )
        # Отправка — второе «забрал точку»: отметка старшей снимается (ADR-0038).
        self._store.close_open_point(base, point, week_start)
        return {"requests": requests, "warnings": warnings}

    def get_for_user(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> dict | None:
        """Заявка раздела для показа (ТЗ F4, ADR-0038).

        Видно всем, кому доступен раздел: состав чужого черновика открыт — по
        нему видно, что точка занята и что в ней за позиции. Право менять
        считает `can_edit`, а не видимость; черновик чужой сестры правит только
        она сама, старшая, заведующий или сестра, которой точку открыли.
        """
        return self._store.get_request(base, point, category, week_start)

    def can_edit(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> bool:
        """Может ли пользователь сохранять/отправлять заявку раздела (ADR-0038).

        Полные роли — всегда; автор — свою; любая сестра — пока старшая открыла
        точку для дополнения; новая заявка — любая сестра (создание черновика).
        """
        if self._has_full_rights(role):
            return True
        request = self._store.get_request(base, point, category, week_start)
        if request is None:
            return True
        if request["author_id"] == user_id:
            return True
        return self._store.open_point_info(base, point, week_start) is not None

    def _require_edit_right(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> None:
        """Запрет на чужой черновик: «точку ведёт другая сестра» (ADR-0038)."""
        if self.can_edit(user_id, role, base, point, category, week_start):
            return
        existing = self._store.get_request(base, point, category, week_start)
        author = existing["author_id"] if existing else None
        raise NeedsForbidden(
            f"Точку «{point}» уже ведёт другая сестра — дополнить её может автор "
            f"заявки, старшая сестра, заведующий или сестра, которой старшая "
            f"открыла точку"
            + (f" (автор — сотрудник #{author})" if author else "")
        )

    def points_for_user(
        self,
        user_id: int,
        role: str,
        category: str,
        week_start: str | None = None,
    ) -> list[dict]:
        """Статусы точек раздела для сетки точек (ADR-0038).

        Статус отдаётся по факту: черновик другой сестры тоже виден — по нему
        точка и помечается «занята». К статусу добавлены автор заявки и право
        правки для этого пользователя, чтобы интерфейс не повторял правила.
        """
        self._validate_category(category)
        week_start = week_start or period.week_start()
        cells: list[dict] = []
        for base, points in self._catalog.bases().items():
            for point in points:
                request = self.get_for_user(
                    user_id, role, base, point, category, week_start
                )
                cells.append(
                    {
                        "base": base,
                        "point": point,
                        "category": category,
                        "status": request["status"] if request else statuses.NONE,
                        "author_id": request["author_id"] if request else None,
                        "can_edit": self.can_edit(
                            user_id, role, base, point, category, week_start
                        ),
                    }
                )
        return cells

    def save(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
        lines: list[dict],
        status: str = statuses.DRAFT,
        consume_open: bool = True,
    ) -> dict:
        """Создать или отредактировать заявку раздела; возвращает полную заявку.

        Права: автор заявки, полная роль (needs.manage) или сестра, которой
        старшая открыла точку (ADR-0038); новая заявка создаётся медсестрой или
        полной ролью. Закрытая неделя — NeedsClosed. Правка отправленной
        возвращает её в черновик — как было на проде. F9: при правке
        существующей заявки исходный автор сохраняется (store.save_request
        перезаписывает author_id, поэтому автор вычисляется здесь). Строки
        проходят _snapshot_lines и проверку соответствия разделу
        (растворы ↔ группа «Растворы»).
        """
        self._validate_category(category)
        existing = self._store.get_request(base, point, category, week_start)
        # Закрытая неделя — самый сильный запрет: его и называем первым.
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — правки запрещены"
            )
        self._require_edit_right(user_id, role, base, point, category, week_start)
        if existing is not None:
            # Точка принадлежит тому, кто её последним сохранил (ADR-0039): после
            # открытия старшей заявку дополняет другая сестра — и точка переходит
            # к ней. Полные роли правят чужое, но автором не становятся: иначе
            # старшая, поправив заявку, отняла бы её у сестры.
            author_id = (
                existing["author_id"] if self._has_full_rights(role) else user_id
            )
        else:
            # Новая заявка: автор — сам пользователь (медсестра или полная роль).
            if role != NURSE and not self._has_full_rights(role):
                raise NeedsForbidden(
                    f"Создание заявки доступно медсестре, старшей сестре или заведующему"
                )
            author_id = user_id
        snapshots = self._snapshot_lines(lines)
        self._validate_lines_section(category, snapshots)
        self._store.save_request(
            base, point, category, week_start, author_id, snapshots, status=status
        )
        saved = self._store.get_request(base, point, category, week_start)
        assert saved is not None  # заявка только что сохранена
        # Сохранение «забирает» точку: отметка старшей снимается (ADR-0038).
        # Общая форма пишет два раздела и снимает отметку один раз в конце,
        # поэтому ей consume_open=False.
        if consume_open:
            self._store.close_open_point(base, point, week_start)
        return saved

    def submit(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
        consume_open: bool = True,
    ) -> dict:
        """Отправить заявку раздела (статус 'sent'); возвращает заявку и предупреждения.

        Отправить может автор, полная роль или сестра, которой старшая открыла
        точку (ADR-0038). Закрытая неделя — NeedsClosed. Строки с qty == 0 не
        блокируют отправку (ТЗ F3/F4) — они попадают в warnings как 'item: 0'.
        """
        request = self._store.get_request(base, point, category, week_start)
        if request is None:
            raise NeedsForbidden(
                f"Заявки {base}/{point} за неделю {week_start} нет — отправлять нечего"
            )
        # Закрытая неделя — самый сильный запрет, называем его первым (как в save).
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — отправка запрещена"
            )
        # Право менять: автор, полная роль или сестра на открытой точке (ADR-0038).
        self._require_edit_right(user_id, role, base, point, category, week_start)
        self._store.set_status(request["id"], statuses.SENT)
        updated = self._store.get_request(base, point, category, week_start)
        assert updated is not None  # заявка существует — только что обновлена
        # Отправка тоже «забирает» точку (ADR-0038); общая форма снимает
        # отметку один раз в конце — consume_open=False.
        if consume_open:
            self._store.close_open_point(base, point, week_start)
        warnings = [
            f"{line['item']}: {line['qty']}"
            for line in updated["lines"]
            if line["qty"] == 0
        ]
        return {"request": updated, "warnings": warnings}

    def open_point(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        week_start: str | None = None,
    ) -> dict:
        """Открыть точку для дополнения другой сестрой (старшая, ADR-0038).

        Точка целиком — оба раздела: форма у сестры одна. Открытие снимает
        запрет «точку ведёт другая сестра», но не меняет статусы заявок: сестра,
        которая дополнит, нажмёт «Сохранить» или «Отправить», и этим заберёт
        точку себе — отметка снимается, точка снова занята.
        """
        if not self._has_full_rights(role):
            raise NeedsForbidden(
                "Открыть точку для дополнения может старшая сестра или заведующий"
            )
        week_start = week_start or period.week_start()
        self._store.open_point(base, point, week_start, user_id)
        return {
            "base": base,
            "point": point,
            "week": week_start,
            "opened": True,
        }

    def open_points(self, week_start: str | None = None) -> list[dict]:
        """Точки, открытые старшей для дополнения (для сетки и доски)."""
        return self._store.open_points(week_start or period.week_start())

    # ── каталог расходки (правка — старшая сестра и заведующий, ADR-0019) ──

    def _require_catalog(self, role: str) -> None:
        """Правка каталога — разрешение needs.catalog (старшая сестра, заведующий)."""
        if not access.has(role, access.NEEDS_CATALOG):
            raise NeedsForbidden(
                "Правка каталога расходки доступна старшей сестре или заведующему"
            )

    @staticmethod
    def _guard_solutions(group: str) -> None:
        """Группа «Растворы» особая: её имя задаёт раздел (ADR-12, ADR-0019).

        Другое написание («растворы», «Растворы ») завело бы вторую группу и
        развалило деление на растворы и медикаменты — просим писать ровно так.
        """
        name = group.strip()
        if name.lower() == SOLUTIONS_GROUP.lower() and name != SOLUTIONS_GROUP:
            raise ValueError(
                f"Группа растворов называется ровно «{SOLUTIONS_GROUP}» — "
                f"раздел определяется её именем"
            )

    def catalog_upsert(self, user_id: int | None, role: str, group: str, name: str, unit: str) -> str:
        """Добавить или изменить позицию каталога; возвращает текст для ответа."""
        self._require_catalog(role)
        self._guard_solutions(group)
        return self._catalog.upsert_item(group, name, unit, employee_id=user_id)

    def catalog_delete_item(self, user_id: int | None, role: str, group: str, name: str) -> str:
        """Убрать позицию каталога; в отправленных заявках остаются снимки."""
        self._require_catalog(role)
        self._guard_solutions(group)
        return self._catalog.delete_item(group, name, employee_id=user_id)

    def catalog_add_point(self, user_id: int | None, role: str, base: str, point: str) -> str:
        """Добавить точку пополнения (база заводится автоматически)."""
        self._require_catalog(role)
        return self._catalog.add_point(base, point, employee_id=user_id)

    def catalog_delete_point(self, user_id: int | None, role: str, base: str, point: str) -> str:
        """Убрать точку пополнения."""
        self._require_catalog(role)
        return self._catalog.delete_point(base, point, employee_id=user_id)

    def catalog_audit(self, role: str, limit: int = 50) -> list[dict]:
        """Журнал правок каталога (кто, когда, что) — старшая сестра и заведующий."""
        self._require_catalog(role)
        return self._catalog.audit(limit)

    def catalog_export(self) -> str:
        """Каталог в YAML (резервная копия глазами)."""
        from docapp.needs import catalog_yaml

        return catalog_yaml.dump(self._catalog.export_data())

    # ── доска и закрытие недель ───────────────────────────────────────

    def board(self, week_start: str | None = None) -> list[dict]:
        """Доска старшей: каждая точка обеих баз по каждому разделу.

        week_start по умолчанию — понедельник текущей недели. Точка даёт
        до двух ячеек — по одной на раздел (solutions/medicaments). Точка
        без заявки раздела получает status 'none' и пустые
        author_id/request_id/updated_at.
        """
        week_start = week_start or period.week_start()
        cells: list[dict] = []
        for base, points in self._catalog.bases().items():
            for point in points:
                for category in (CATEGORY_SOLUTIONS, CATEGORY_MEDICAMENTS):
                    request = self._store.get_request(base, point, category, week_start)
                    if request is None:
                        cells.append(
                            {
                                "base": base,
                                "point": point,
                                "category": category,
                                "status": statuses.NONE,
                                "author_id": None,
                                "request_id": None,
                                "updated_at": None,
                            }
                        )
                    else:
                        cells.append(
                            {
                                "base": base,
                                "point": point,
                                "category": category,
                                "status": request["status"],
                                "author_id": request["author_id"],
                                "request_id": request["id"],
                                "updated_at": request["updated_at"],
                            }
                        )
        return cells

    def close(
        self,
        user_id: int,
        role: str,
        base: str,
        category: str,
        week_start: str | None = None,
    ) -> dict:
        """Закрыть неделю для базы и раздела (только head_nurse/head).

        Неотправленные точки не блокируют закрытие (ТЗ A2) — они
        возвращаются в 'unsent_points' как предупреждение (по разделу).
        """
        if not statuses.WEEK.can(statuses.OPEN, statuses.CLOSE, role):
            raise NeedsForbidden(
                f"Закрытие недели доступно только старшей сестре или заведующему"
            )
        self._validate_category(category)
        week_start = week_start or period.week_start()
        sent_points = {
            req["point"]
            for req in self._store.list_requests(base, category, week_start)
            if req["status"] == statuses.SENT
        }
        unsent_points = [
            point for point in self._catalog.points(base) if point not in sent_points
        ]
        self._store.close(base, category, week_start, user_id)
        return {"closed": True, "unsent_points": unsent_points}

    def reopen(
        self,
        user_id: int,
        role: str,
        base: str,
        category: str,
        week_start: str | None = None,
    ) -> dict:
        """Переоткрыть неделю для базы и раздела (только head_nurse/head)."""
        if not statuses.WEEK.can(statuses.CLOSED, statuses.REOPEN, role):
            raise NeedsForbidden(
                f"Переоткрытие недели доступно только старшей сестре или заведующему"
            )
        self._validate_category(category)
        week_start = week_start or period.week_start()
        self._store.reopen(base, category, week_start)
        return {"reopened": True}

    def is_closed(self, base: str, category: str, week_start: str | None = None) -> bool:
        """Закрыта ли неделя для базы и раздела (пасс-тру в хранилище)."""
        return self._store.is_closed(base, category, week_start or period.week_start())

    def closed_sections(self, week_start: str | None = None) -> list[dict]:
        """Закрытые разделы недели (base, category) — для отображения закрытий."""
        return self._store.closed_sections(week_start or period.week_start())
