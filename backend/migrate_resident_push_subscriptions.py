"""Allow resident and staff accounts to share a browser push endpoint.

Run from ``backend`` against the configured PostgreSQL application database.
Existing subscription rows remain owned by their staff ``user_id`` values.
"""

from sqlalchemy import inspect, text

from app import app
from models import db


def _quoted(name):
    return db.engine.dialect.identifier_preparer.quote(name)


def _drop_endpoint_only_unique_constraints(connection):
    inspector = inspect(connection)
    for constraint in inspector.get_unique_constraints('push_subscriptions'):
        if constraint.get('column_names') == ['endpoint']:
            name = constraint.get('name')
            if name:
                connection.execute(text(
                    f"ALTER TABLE {_quoted('push_subscriptions')} "
                    f"DROP CONSTRAINT {_quoted(name)}"
                ))

    inspector = inspect(connection)
    for index in inspector.get_indexes('push_subscriptions'):
        if index.get('unique') and index.get('column_names') == ['endpoint']:
            name = index.get('name')
            if name:
                connection.execute(text(
                    f"DROP INDEX IF EXISTS {_quoted('public')}.{_quoted(name)}"
                ))


def _add_foreign_key_if_missing(connection):
    foreign_keys = inspect(connection).get_foreign_keys('push_subscriptions')
    if any(
        'resident_account_id' in key.get('constrained_columns', [])
        for key in foreign_keys
    ):
        return
    connection.execute(text(
        f"ALTER TABLE {_quoted('push_subscriptions')} "
        f"ADD CONSTRAINT {_quoted('fk_push_subscriptions_resident_account')} "
        f"FOREIGN KEY ({_quoted('resident_account_id')}) "
        "REFERENCES resident_accounts(id) ON DELETE CASCADE"
    ))


def run_migration():
    if db.engine.dialect.name != 'postgresql':
        raise RuntimeError('This migration must run against the PostgreSQL application database.')

    with db.engine.begin() as connection:
        tables = set(inspect(connection).get_table_names())
        required_tables = {'push_subscriptions', 'resident_accounts'}
        missing_tables = required_tables - tables
        if missing_tables:
            raise RuntimeError(f"Required tables are missing: {', '.join(sorted(missing_tables))}")

        columns = {
            column['name']
            for column in inspect(connection).get_columns('push_subscriptions')
        }
        if 'resident_account_id' not in columns:
            connection.execute(text(
                f"ALTER TABLE {_quoted('push_subscriptions')} "
                f"ADD COLUMN {_quoted('resident_account_id')} INTEGER"
            ))

        connection.execute(text(
            f"ALTER TABLE {_quoted('push_subscriptions')} "
            f"ALTER COLUMN {_quoted('user_id')} DROP NOT NULL"
        ))
        _drop_endpoint_only_unique_constraints(connection)
        _add_foreign_key_if_missing(connection)

        checks = inspect(connection).get_check_constraints('push_subscriptions')
        if not any(
            check.get('name') == 'ck_push_subscriptions_single_owner'
            for check in checks
        ):
            connection.execute(text(
                f"ALTER TABLE {_quoted('push_subscriptions')} "
                f"ADD CONSTRAINT {_quoted('ck_push_subscriptions_single_owner')} "
                "CHECK ((user_id IS NOT NULL AND resident_account_id IS NULL) "
                "OR (user_id IS NULL AND resident_account_id IS NOT NULL))"
            ))

        connection.execute(text(
            f"CREATE UNIQUE INDEX IF NOT EXISTS "
            f"{_quoted('uq_push_subscriptions_staff_endpoint')} "
            f"ON {_quoted('push_subscriptions')} (user_id, endpoint) "
            "WHERE user_id IS NOT NULL"
        ))
        connection.execute(text(
            f"CREATE UNIQUE INDEX IF NOT EXISTS "
            f"{_quoted('uq_push_subscriptions_resident_endpoint')} "
            f"ON {_quoted('push_subscriptions')} (resident_account_id, endpoint) "
            "WHERE resident_account_id IS NOT NULL"
        ))

    print('Resident and staff push subscriptions can now share browser endpoints.')


if __name__ == '__main__':
    with app.app_context():
        run_migration()
