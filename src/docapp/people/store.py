"""Сотрудники: схема таблицы и хранилище на SQLite.

Модуль `people` владеет сотрудниками: их таблица и их хранилище (ADR-0017).
Остальные модули берут справочник сотрудников через контейнер этого модуля, а не
запросом к его таблице.

Схема появилась делением прежнего `storage/sqlite_store.py`, где в одном файле
жили сотрудники, анестезии и «активная сестра»: у таблиц разные владельцы, значит
и схемы разные — версия схемы ведётся на модуль (ADR-0016).

Абстрактных портов (`EmployeeStore` и соседей) здесь нет: адаптер один, а порт
без второй реализации — гипотетический шов (ADR-0017). Интерфейс, который нужен
соседям, объявляет сам потребитель — см. `distribution/service.RecordsInterface`.
"""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime

from docapp.core.db import Schema, SqliteStore
from docapp.domain.employee import HEAD_NURSE, NURSE, Employee

_EMPLOYEES_SQL = """
CREATE TABLE IF NOT EXISTS employees (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    last_name     TEXT NOT NULL,
    first_name    TEXT NOT NULL,
    middle_name   TEXT NOT NULL DEFAULT '',
    role          TEXT NOT NULL,
    login         TEXT UNIQUE,
    password_hash TEXT,
    buh_id        TEXT,
    active        INTEGER NOT NULL DEFAULT 1
);
"""

#: Гранты поверх роли (ADR-0047). Одна строка на грант сотрудника; `editor`
#: добавляет права редактора, не меняя роль и врачебные права.
_GRANTS_SQL = """
CREATE TABLE IF NOT EXISTS employee_grants (
    employee_id INTEGER NOT NULL REFERENCES employees(id),
    grant       TEXT NOT NULL,
    granted_by  INTEGER,
    granted_at  TEXT NOT NULL,
    PRIMARY KEY (employee_id, grant)
);
CREATE INDEX IF NOT EXISTS idx_employee_grants_grant ON employee_grants(grant);
"""

_SCHEMA = _EMPLOYEES_SQL + _GRANTS_SQL

#: Версия схемы сотрудников: v2 добавила флаг активности (увольнение, ADR-0030),
#: v3 — таблицу грантов поверх роли (ADR-0047).
SCHEMA_VERSION = 3

#: Миграции: добавление колонки с константным значением умеет и старый SQLite на
#: хостинге (в отличие от `DROP COLUMN`, которому нужна 3.35). Пересборка таблицы
#: здесь не нужна, и это важно: на `employees` висят внешние ключи четырёх модулей.
_MIGRATIONS: list[tuple[int, str, list[str]]] = [
    (
        2,
        "add active flag for dismissed employees",
        ["ALTER TABLE employees ADD COLUMN active INTEGER NOT NULL DEFAULT 1"],
    ),
    (
        3,
        "add employee grants over role (editor)",
        [
            "CREATE TABLE IF NOT EXISTS employee_grants ("
            "employee_id INTEGER NOT NULL REFERENCES employees(id), "
            "grant TEXT NOT NULL, "
            "granted_by INTEGER, "
            "granted_at TEXT NOT NULL, "
            "PRIMARY KEY (employee_id, grant))",
            "CREATE INDEX IF NOT EXISTS idx_employee_grants_grant "
            "ON employee_grants(grant)",
        ],
    ),
]

SCHEMA = Schema(
    module="people", sql=_SCHEMA, version=SCHEMA_VERSION, migrations=_MIGRATIONS
)


class SqliteEmployeeStore(SqliteStore):
    """Сотрудники в SQLite-файле."""

    schema = SCHEMA

    def add(self, employee: Employee) -> Employee:
        cur = self._conn.execute(
            "INSERT INTO employees (last_name, first_name, middle_name, role, login, password_hash, buh_id, active) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                employee.last_name,
                employee.first_name,
                employee.middle_name,
                employee.role,
                employee.login,
                employee.password_hash,
                employee.buh_id,
                1 if employee.active else 0,
            ),
        )
        self._conn.commit()
        return replace(employee, id=cur.lastrowid)

    def get_by_id(self, employee_id: int) -> Employee | None:
        row = self._conn.execute(
            "SELECT * FROM employees WHERE id = ?", (employee_id,)
        ).fetchone()
        return self._row_to_employee(row) if row else None

    def get_by_login(self, login: str) -> Employee | None:
        row = self._conn.execute(
            "SELECT * FROM employees WHERE login = ?", (login,)
        ).fetchone()
        return self._row_to_employee(row) if row else None

    def list_all(self) -> list[Employee]:
        rows = self._conn.execute(
            "SELECT * FROM employees ORDER BY last_name, first_name"
        ).fetchall()
        return [self._row_to_employee(r) for r in rows]

    def list_nurse_staff(self) -> list[Employee]:
        """Сестринский состав для выбора в паре с врачом: медсёстры и старшие сёстры.

        Старшая сестра тоже работает в смене, поэтому врач может записать её
        в пару — решение владельца от 11.09.2026. Права ролей (ADR-0023) это не
        меняет: расширен только справочный список.

        Уволенные (ADR-0030) в выбор не попадают: они остаются в базе ради
        прошлых записей и заявок, но новой бригады с ними не собрать.
        """
        rows = self._conn.execute(
            "SELECT * FROM employees WHERE role IN (?, ?) AND active = 1 "
            "ORDER BY last_name, first_name",
            (NURSE, HEAD_NURSE),
        ).fetchall()
        return [self._row_to_employee(r) for r in rows]

    def set_active(self, employee_id: int, active: bool) -> None:
        """Уволить сотрудника или вернуть его (ADR-0030).

        Строка не удаляется: на неё ссылаются записи анестезий, заявки,
        дежурства и подпись. Уволенный не входит в систему и не появляется
        в выборе бригады; прошлые записи остаются с его ФИО.
        """
        cur = self._conn.execute(
            "UPDATE employees SET active = ? WHERE id = ?",
            (1 if active else 0, employee_id),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"Сотрудник с id {employee_id} не найден")

    def set_password(self, employee_id: int, password_hash: str) -> None:
        """Заменить пароль сотрудника (панель заведующего, ADR-0030)."""
        cur = self._conn.execute(
            "UPDATE employees SET password_hash = ? WHERE id = ?",
            (password_hash, employee_id),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"Сотрудник с id {employee_id} не найден")

    def update(self, employee: Employee) -> None:
        """Переписать карточку сотрудника (ADR-0030).

        Пишутся все поля карточки, включая логин и хеш пароля: вызывающий
        передаёт целого `Employee`, а он не соберётся с логином без пароля
        (`__post_init__`). Активность сюда не входит — она меняется отдельным
        методом, чтобы правка имени не возвращала уволенного.
        """
        if employee.id is None:
            raise ValueError("update требует сотрудника с id")
        cur = self._conn.execute(
            "UPDATE employees SET last_name = ?, first_name = ?, middle_name = ?, "
            "role = ?, login = ?, password_hash = ?, buh_id = ? WHERE id = ?",
            (
                employee.last_name,
                employee.first_name,
                employee.middle_name,
                employee.role,
                employee.login,
                employee.password_hash,
                employee.buh_id,
                employee.id,
            ),
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"Сотрудник с id {employee.id} не найден")

    def update_buh_id(self, employee_id: int, buh_id: str) -> None:
        cur = self._conn.execute(
            "UPDATE employees SET buh_id = ? WHERE id = ?", (buh_id, employee_id)
        )
        self._conn.commit()
        if cur.rowcount == 0:
            raise KeyError(f"Сотрудник с id {employee_id} не найден")

    # ── гранты поверх роли (ADR-0047) ───────────────────────────────

    def grant_editor(self, employee_id: int, actor: Employee | None) -> None:
        """Выдать грант `editor`; роль и врачебные права не меняются.

        Без логина сотрудник всё равно не входит в систему, поэтому грант
        бессмысленен и отклоняется с понятным текстом (его показывает панель).
        Повторная выдача обновляет, кто и когда выдал.
        """
        target = self.get_by_id(employee_id)
        if target is None:
            raise KeyError(f"Сотрудник с id {employee_id} не найден")
        if not target.login:
            raise ValueError(
                "У сотрудника нет логина: без учётной записи грант не даст входа"
            )
        granted_by = getattr(actor, "id", actor)
        self._conn.execute(
            "INSERT INTO employee_grants "
            "(employee_id, grant, granted_by, granted_at) VALUES (?, 'editor', ?, ?) "
            "ON CONFLICT(employee_id, grant) DO UPDATE SET "
            "granted_by = excluded.granted_by, granted_at = excluded.granted_at",
            (employee_id, granted_by, datetime.now().isoformat(timespec="seconds")),
        )
        self._conn.commit()

    def revoke_editor(self, employee_id: int, actor: Employee | None = None) -> None:
        """Снять грант `editor`: доступ пропадает сразу, роль остаётся прежней."""
        target = self.get_by_id(employee_id)
        if target is None:
            raise KeyError(f"Сотрудник с id {employee_id} не найден")
        self._conn.execute(
            "DELETE FROM employee_grants WHERE employee_id = ? AND grant = 'editor'",
            (employee_id,),
        )
        self._conn.commit()

    def editor_grants(self) -> list[dict]:
        """Все выданные гранты `editor`: кто, кем и когда (для панели и тестов)."""
        rows = self._conn.execute(
            "SELECT employee_id, grant, granted_by, granted_at "
            "FROM employee_grants WHERE grant = 'editor' "
            "ORDER BY employee_id"
        ).fetchall()
        return [dict(row) for row in rows]

    def has_editor_grant(self, employee_id: int) -> bool:
        """Выдан ли сотруднику грант `editor`."""
        row = self._conn.execute(
            "SELECT 1 FROM employee_grants WHERE employee_id = ? AND grant = 'editor'",
            (employee_id,),
        ).fetchone()
        return row is not None

    def _grants_for(self, employee_id: int | None) -> tuple[str, ...]:
        if employee_id is None:
            return ()
        rows = self._conn.execute(
            "SELECT grant FROM employee_grants WHERE employee_id = ? ORDER BY grant",
            (employee_id,),
        ).fetchall()
        return tuple(row["grant"] for row in rows)

    def _row_to_employee(self, row: sqlite3.Row) -> Employee:
        return Employee(
            id=row["id"],
            last_name=row["last_name"],
            first_name=row["first_name"],
            middle_name=row["middle_name"],
            role=row["role"],
            login=row["login"],
            password_hash=row["password_hash"],
            buh_id=row["buh_id"],
            active=bool(row["active"]),
            grants=self._grants_for(row["id"]),
        )
