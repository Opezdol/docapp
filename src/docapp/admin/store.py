"""Состояние разделов: какие включены (ADR-0030, шаг 1.4 ТЗ панели).

Своя таблица у панели одна: `admin_sections`. Строки нет — раздел включён;
это и есть состояние по умолчанию, поэтому миграция данных не нужна.

Выключение не трогает ни схему раздела, ни его данные, ни файлы: `docapp
migrate` и бэкап ходят по `MODULES` и о тумблере не знают (ADR-0016).
"""

from __future__ import annotations

from datetime import datetime

from docapp.core.db import Schema, SqliteStore

_SCHEMA = """
CREATE TABLE IF NOT EXISTS admin_sections (
    module     TEXT PRIMARY KEY,
    enabled    INTEGER NOT NULL DEFAULT 1,
    changed_at TEXT NOT NULL DEFAULT '',
    changed_by INTEGER REFERENCES employees(id)
);
"""

#: Схема панели: одна таблица, отдельной версии хватает.
SCHEMA = Schema(module="admin", sql=_SCHEMA, version=1)

#: Что лежит в таблице по разделу: включён, когда и кем изменено.
SectionState = tuple[bool, str, int | None]


def _now() -> str:
    """Момент изменения — ISO-строка, как таймстемпы остальных хранилищ."""
    return datetime.now().isoformat(timespec="seconds")


class SqliteSectionStore(SqliteStore):
    """Состояние разделов в единой БД."""

    schema = SCHEMA

    def is_enabled(self, module: str) -> bool:
        """Раздел включён? Нет строки — да (состояние по умолчанию)."""
        row = self._conn.execute(
            "SELECT enabled FROM admin_sections WHERE module = ?", (module,)
        ).fetchone()
        return True if row is None else bool(row["enabled"])

    def state(self) -> dict[str, SectionState]:
        """Все записанные состояния: раздел → (включён, когда, кто)."""
        rows = self._conn.execute(
            "SELECT module, enabled, changed_at, changed_by FROM admin_sections"
        ).fetchall()
        return {
            row["module"]: (bool(row["enabled"]), row["changed_at"], row["changed_by"])
            for row in rows
        }

    def set_enabled(self, module: str, enabled: bool, changed_by: int | None) -> None:
        """Записать состояние раздела; повторное выключение обновляет запись."""
        self._conn.execute(
            "INSERT INTO admin_sections (module, enabled, changed_at, changed_by) "
            "VALUES (?, ?, ?, ?) "
            "ON CONFLICT(module) DO UPDATE SET "
            "enabled = excluded.enabled, changed_at = excluded.changed_at, "
            "changed_by = excluded.changed_by",
            (module, 1 if enabled else 0, _now(), changed_by),
        )
        self._conn.commit()
