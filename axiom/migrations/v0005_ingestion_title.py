"""Add the optional learner-supplied title to staged source jobs."""


def upgrade(connection):
    connection.exec_driver_sql(
        "ALTER TABLE ingestion_job ADD COLUMN input_title VARCHAR(200) NOT NULL DEFAULT ''"
    )
