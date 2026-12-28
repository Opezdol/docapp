"""Грант «Редактор» в people v3 (ADR-0047): хранилище и миграция v2 → v3."""

import sqlite3

import pytest

from docapp.auth.passwords import hash_password
from docapp.core import access
from docapp.core.db import declared_tables, init_version_table
from docapp.domain.employee import DOCTOR, HEAD, Employee
from docapp.people.store import SCHEMA, SCHEMA_VERSION, SqliteEmployeeStore
from factories import make_db


def _people(store: SqliteEmployeeStore):
    doctor = store.add(
        Employee(
            last_name="Иванов",
            first_name="Иван",
            role=DOCTOR,
            login="ivanov",
            password_hash=hash_password("secret"),
        )
    )
    head = store.add(
        Employee(
            last_name="Петров",
            first_name="Пётр",
            role=HEAD,
            login="petrov",
            password_hash=hash_password("secret"),
        )
    )
    no_login = store.add(
        Employee(last_name="Сидорова", first_name="Анна", role=DOCTOR)
    )
    return doctor, head, no_login


def test_grant_editor_over_role_and_revoke(tmp_path):
    db = make_db(tmp_path)
    assert SCHEMA_VERSION == 3
    store = SqliteEmployeeStore(db)
    doctor, head, no_login = _people(store)

    store.grant_editor(doctor.id, head)
    granted = store.get_by_id(doctor.id)
    assert granted.role == DOCTOR
    assert granted.grants == ("editor",)
    assert access.has(granted, access.ORDERS_READ) is True
    assert access.has(granted, access.ORDERS_CURATE) is True
    assert access.has(granted, access.RECORDS_EDIT) is True
    assert access.has(granted, access.SIGNATURES_OWN) is True
    assert access.has(granted, access.ORDERS_MANAGE) is False

    rows = store.editor_grants()
    assert len(rows) == 1
    assert rows[0]["employee_id"] == doctor.id
    assert rows[0]["grant"] == "editor"
    assert rows[0]["granted_by"] == head.id
    assert rows[0]["granted_at"]
    assert store.has_editor_grant(doctor.id) is True

    store.revoke_editor(doctor.id, head)
    revoked = store.get_by_id(doctor.id)
    assert revoked.role == DOCTOR
    assert revoked.grants == ()
    assert store.editor_grants() == []
    assert access.has(revoked, access.ORDERS_READ) is False
    assert access.has(revoked, access.RECORDS_EDIT) is True

    with pytest.raises(ValueError, match="логина"):
        store.grant_editor(no_login.id, head)
    with pytest.raises(KeyError):
        store.grant_editor(99999, head)


def test_grants_are_loaded_in_list_all(tmp_path):
    db = make_db(tmp_path)
    store = SqliteEmployeeStore(db)
    doctor, head, _ = _people(store)
    store.grant_editor(doctor.id, head)
    found = {person.id: person for person in store.list_all()}
    assert found[doctor.id].grants == ("editor",)
    assert found[head.id].grants == ()


def test_migration_from_people_v2_creates_grants_table(tmp_path):
    """Старая БД на v2 получает employee_grants, сотрудники остаются."""
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    try:
        init_version_table(conn)
        conn.execute(declared_tables(SCHEMA)["employees"][1])
        conn.execute(
            "INSERT INTO schema_migrations (module, version, applied_at, note) "
            "VALUES ('people', 2, '2026-12-01T00:00:00', 'до грантов')"
        )
        conn.execute(
            "INSERT INTO employees (last_name, first_name, role, login, password_hash) "
            "VALUES ('Иванов', 'Иван', 'doctor', 'ivanov', 'hash')"
        )
        conn.commit()
    finally:
        conn.close()

    store = SqliteEmployeeStore(db)
    try:
        person = store.get_by_login("ivanov")
        assert person is not None
        assert person.grants == ()
        store.grant_editor(person.id, None)
        assert store.get_by_id(person.id).grants == ("editor",)
        assert store.editor_grants()[0]["employee_id"] == person.id
    finally:
        store.close_conn()

    conn = sqlite3.connect(db)
    try:
        version = conn.execute(
            "SELECT MAX(version) FROM schema_migrations WHERE module = 'people'"
        ).fetchone()[0]
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
    finally:
        conn.close()
    assert version == 3
    assert "employee_grants" in tables
