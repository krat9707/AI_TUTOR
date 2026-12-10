"""Allow the existing PDF chat identifier prefix plus a full UUID in PostgreSQL."""


def upgrade(connection):
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql("ALTER TABLE interaction ALTER COLUMN thread_id TYPE VARCHAR(80)")
    # SQLite already accepts strings above declared VARCHAR lengths. Avoid a
    # table rewrite for a restriction it does not enforce; transfer uses the
    # current model's 80-character target constraint.
