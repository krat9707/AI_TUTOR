"""Store short-lived request admission counters shared by web replicas."""

from sqlalchemy import BigInteger, Column, Index, MetaData, String, Table


def upgrade(connection):
    budgets = Table("request_budget", MetaData(), Column("key", String(64), primary_key=True),
                    Column("next_at_ms", BigInteger, nullable=False))
    budgets.create(connection)
    Index("ix_request_budget_next_at", budgets.c.next_at_ms).create(connection)
