"""Replace disposable plaintext Supadata keys with a private credential store."""

from sqlalchemy import Column, ForeignKey, Integer, LargeBinary, MetaData, Table


def upgrade(connection):
    metadata = MetaData()
    Table("user", metadata, Column("id", Integer, primary_key=True))
    Table("supadata_credential", metadata,
          Column("user_id", Integer, ForeignKey("user.id", ondelete="CASCADE"), primary_key=True),
          Column("ciphertext", LargeBinary, nullable=False)).create(connection)
    connection.exec_driver_sql('ALTER TABLE "user" DROP COLUMN supadata_key')
