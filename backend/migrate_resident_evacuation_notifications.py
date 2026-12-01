"""Add resident account ownership and event deduplication to notifications.

Run from ``backend`` with the configured PostgreSQL database before deploying
the in-app resident notification code. Existing rows remain attached to
``user_id`` and therefore remain staff-owned.
"""

from sqlalchemy import inspect, text

from app import app
from models import db


def _quoted(name):
    return db.engine.dialect.identifier_preparer.quote(name)


def _add_foreign_key_if_missing(connection, table_name, column_name, constraint_name):
    inspector = inspect(connection)
    foreign_keys = inspector.get_foreign_keys(table_name)
    if any(column_name in fk.get('constrained_columns', []) for fk in foreign_keys):
        return
    connection.execute(text(
        f"ALTER TABLE {_quoted(table_name)} ADD CONSTRAINT {_quoted(constraint_name)} "
        f"FOREIGN KEY ({_quoted(column_name)}) REFERENCES resident_accounts(id) ON DELETE CASCADE"
    ))


def _add_check_if_missing(connection, table_name, constraint_name, expression):
    checks = inspect(connection).get_check_constraints(table_name)
    if any(check.get('name') == constraint_name for check in checks):
        return
    connection.execute(text(
        f"ALTER TABLE {_quoted(table_name)} ADD CONSTRAINT {_quoted(constraint_name)} "
        f"CHECK ({expression})"
    ))


def run_migration():
    if db.engine.dialect.name != 'postgresql':
        raise RuntimeError('This migration must run against the PostgreSQL application database.')

    with db.engine.begin() as connection:
        tables = set(inspect(connection).get_table_names())
        required_tables = {'staff_notifications', 'resident_accounts'}
        missing_tables = required_tables - tables
        if missing_tables:
            raise RuntimeError(f"Required tables are missing: {', '.join(sorted(missing_tables))}")

        for table_name, column_name, definition in (
            ('staff_notifications', 'resident_account_id', 'INTEGER'),
            ('staff_notifications', 'event_key', 'VARCHAR(192)'),
        ):
            columns = {column['name'] for column in inspect(connection).get_columns(table_name)}
            if column_name not in columns:
                connection.execute(text(
                    f"ALTER TABLE {_quoted(table_name)} ADD COLUMN {_quoted(column_name)} {definition}"
                ))

        connection.execute(text(
            'ALTER TABLE staff_notifications ALTER COLUMN user_id DROP NOT NULL'
        ))

        _add_foreign_key_if_missing(
            connection,
            'staff_notifications',
            'resident_account_id',
            'fk_staff_notifications_resident_account',
        )

        _add_check_if_missing(
            connection,
            'staff_notifications',
            'ck_staff_notifications_single_recipient',
            '(user_id IS NOT NULL AND resident_account_id IS NULL) OR '
            '(user_id IS NULL AND resident_account_id IS NOT NULL)',
        )

        for index_name, table_name, columns in (
            ('uq_staff_notifications_resident_event_key', 'staff_notifications', 'resident_account_id, event_key'),
        ):
            connection.execute(text(
                f"CREATE UNIQUE INDEX IF NOT EXISTS {_quoted(index_name)} "
                f"ON {_quoted(table_name)} ({columns})"
            ))

    print('Resident evacuation notification schema is up to date.')


if __name__ == '__main__':
    with app.app_context():
        run_migration()
