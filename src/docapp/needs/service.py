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
        self, base: str, point: str, category: str, week_start: str
    ) -> None:
        """Отправленная заявка и закрытая неделя — запрет (ADR-0036).

        Отдельная проверка нужна общей форме: она пишет два раздела сразу, и
        без неё первый раздел уже сохранился бы, а второй упал.
        """
        existing = self._store.get_request(base, point, category, week_start)
        if existing is not None and existing["status"] != statuses.DRAFT:
            raise NeedsForbidden(
                f"Раздел «{category}» точки {point} за неделю {week_start} отправлен — "
                f"правка закрыта; вернуть его в черновик может старшая сестра"
            )
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — правки запрещены"
            )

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
            self._ensure_editable(base, point, category, week_start)
        saved: dict[str, dict | None] = {
            CATEGORY_SOLUTIONS: None,
            CATEGORY_MEDICAMENTS: None,
        }
        for category in categories:
            saved[category] = self.save(
                user_id, role, base, point, category, week_start, grouped[category]
            )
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
        """Сохранить и отправить оба раздела, представленные в общей форме.

        Возвращает {requests: {раздел: заявка|None}, warnings: [...]} — строки
        с нулевым количеством помечаются разделом, чтобы сестра видела, где
        искать позицию.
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
            self._ensure_editable(base, point, category, week_start)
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
                user_id, role, base, point, category, week_start, grouped[category]
            )
            result = self.submit(user_id, role, base, point, category, week_start)
            requests[category] = result["request"]
            warnings.extend(
                f"«{labels[category]}» {warning}" for warning in result["warnings"]
            )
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
        """Заявка раздела (ТЗ F4, ADR-0036).

        Черновик общий для сестёр: старшая возвращает отправленную заявку в
        черновик, и дополнить её может любая сестра, а не только автор. Поэтому
        заявка видна всем, кому доступен раздел; user_id и role остаются в
        подписи ради точек вызова и будущих ограничений по роли.
        """
        return self._store.get_request(base, point, category, week_start)

    def points_for_user(
        self,
        user_id: int,
        role: str,
        category: str,
        week_start: str | None = None,
    ) -> list[dict]:
        """Статусы всех точек раздела с точки зрения пользователя (цветовая индикация).

        Для медсестры: своя заявка — draft/sent, чужая отправленная — sent,
        чужой черновик и отсутствие заявки — 'none' (как get_for_user).
        head_nurse/head видят всё (как board, но без авторства).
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
                        "status": request["status"] if request else statuses.NONE,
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
    ) -> dict:
        """Создать или отредактировать заявку раздела; возвращает полную заявку.

        Права: автор заявки или полная роль (needs.manage); новая заявка
        создаётся медсестрой или полной ролью. Закрытая неделя — NeedsClosed.
        F9: при правке существующей заявки исходный автор сохраняется
        (store.save_request перезаписывает author_id, поэтому автор
        вычисляется здесь). Строки проходят _snapshot_lines и проверку
        соответствия разделу (растворы ↔ группа «Растворы»).
        """
        self._validate_category(category)
        existing = self._store.get_request(base, point, category, week_start)
        # Закрытая неделя — самый сильный запрет: его и называем первым, иначе
        # «уже отправлена» скрыло бы настоящую причину отказа.
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — правки запрещены"
            )
        if existing is not None:
            # Правка существующей заявки (ADR-0036): только черновик, и его
            # может дополнить любая сестра — не только автор. Отправленную
            # в работу возвращает откат (revert), а не правка.
            if not statuses.REQUEST.can(existing["status"], statuses.EDIT, role):
                raise NeedsForbidden(
                    f"Заявка {base}/{point} за неделю {week_start} отправлена — "
                    f"правка закрыта; вернуть её в черновик может старшая сестра"
                )
            if role != NURSE and not self._has_full_rights(role):
                raise NeedsForbidden(
                    f"Правка заявки ({base}/{point}, {week_start}) доступна "
                    f"медсестре, старшей сестре или заведующему"
                )
            author_id = existing["author_id"]  # F9: исходного автора не трогаем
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
        return saved

    def submit(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> dict:
        """Отправить заявку раздела (статус 'sent'); возвращает заявку и предупреждения.

        Отправить может любая сестра: черновик общий (ADR-0036). Закрытая
        неделя — NeedsClosed. Повторная отправка уже отправленной заявки —
        NeedsForbidden: сначала старшая возвращает её в черновик.
        Строки с qty == 0 не блокируют отправку (ТЗ F3/F4) — они попадают
        в warnings как 'item: 0'.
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
        # Переход «черновик → отправлено» объявлен в needs/statuses (ADR-0018):
        # из отправленной заявки отправлять нечего, и это видно по таблице.
        if not statuses.REQUEST.can(request["status"], statuses.SUBMIT, role):
            raise NeedsForbidden(
                f"Заявка {base}/{point} за неделю {week_start} уже отправлена — "
                f"повторная отправка недоступна"
            )
        self._store.set_status(request["id"], statuses.SENT)
        updated = self._store.get_request(base, point, category, week_start)
        assert updated is not None  # заявка существует — только что обновлена
        warnings = [
            f"{line['item']}: {line['qty']}"
            for line in updated["lines"]
            if line["qty"] == 0
        ]
        return {"request": updated, "warnings": warnings}

    def revert(
        self,
        user_id: int,
        role: str,
        base: str,
        point: str,
        category: str,
        week_start: str,
    ) -> dict:
        """Вернуть отправленную заявку в черновик (старшая сестра, ADR-0036).

        Нужно, когда после отправки выяснилось, что точку надо дополнить: пока
        заявка «отправлена», её не правит никто; после отката её может
        дополнить любая сестра, а повторная отправка снова закрывает.
        Закрытая неделя — NeedsClosed: сначала откройте её заново.
        """
        self._validate_category(category)
        request = self._store.get_request(base, point, category, week_start)
        if request is None:
            raise NeedsForbidden(
                f"Заявки {base}/{point} за неделю {week_start} нет — возвращать нечего"
            )
        if self._store.is_closed(base, category, week_start):
            raise NeedsClosed(
                f"Неделя {week_start} для базы «{base}» закрыта — сначала откройте её заново"
            )
        if request["status"] != statuses.SENT:
            raise NeedsForbidden(
                f"Заявка {base}/{point} за неделю {week_start} ещё не отправлена — "
                f"возвращать в черновик нечего"
            )
        if not statuses.REQUEST.can(request["status"], statuses.REVERT, role):
            raise NeedsForbidden(
                "Вернуть заявку в черновик может старшая сестра или заведующий"
            )
        self._store.set_status(request["id"], statuses.DRAFT)
        reverted = self._store.get_request(base, point, category, week_start)
        assert reverted is not None  # заявка существует — только что обновлена
        return reverted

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
        """Переоткрыть неделю для базы и раздела (только head_nurse/head).

        Вместе с неделей в черновик возвращаются её отправленные заявки: иначе
        «Открыть заново» открывало бы неделю, но не заявки — их не правит никто,
        пока не сделан откат (ADR-0036).
        """
        if not statuses.WEEK.can(statuses.CLOSED, statuses.REOPEN, role):
            raise NeedsForbidden(
                f"Переоткрытие недели доступно только старшей сестре или заведующему"
            )
        self._validate_category(category)
        week_start = week_start or period.week_start()
        self._store.reopen(base, category, week_start)
        reverted = self._store.revert_sent(base, category, week_start)
        return {"reopened": True, "reverted": reverted}

    def is_closed(self, base: str, category: str, week_start: str | None = None) -> bool:
        """Закрыта ли неделя для базы и раздела (пасс-тру в хранилище)."""
        return self._store.is_closed(base, category, week_start or period.week_start())

    def closed_sections(self, week_start: str | None = None) -> list[dict]:
        """Закрытые разделы недели (base, category) — для отображения закрытий."""
        return self._store.closed_sections(week_start or period.week_start())
