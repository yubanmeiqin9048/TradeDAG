from __future__ import annotations

from sqlite3 import Connection

from pydantic import TypeAdapter

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.db.schema import SchemaComponent
from tradedag.platform.db.tx_runtime import read_conn, write_conn

from .models import Publication, PublicationKey

_PUBLICATION = TypeAdapter(Publication)


def _install_sources_tables(conn: Connection) -> None:
    conn.execute(
        "CREATE TABLE source_publications "
        "(plugin_id TEXT NOT NULL, context TEXT NOT NULL, trading_date TEXT NOT NULL, strategy TEXT NOT NULL, "
        "data TEXT NOT NULL, PRIMARY KEY(plugin_id,context,trading_date,strategy))"
    )


SOURCES_SCHEMA = SchemaComponent(
    name="sources",
    tables=("source_publications",),
    indexes=(),
    install=_install_sources_tables,
)


class SourceStore:
    def get_publication(self, tx: ReadTx, key: PublicationKey) -> Publication | None:
        row = (
            read_conn(tx)
            .execute(
                "SELECT data FROM source_publications "
                "WHERE plugin_id=? AND context=? AND trading_date=? AND strategy=?",
                key,
            )
            .fetchone()
        )
        return _PUBLICATION.validate_json(row[0]) if row else None

    def save_publication(self, tx: WriteTx, key: PublicationKey, value: Publication) -> None:
        write_conn(tx).execute(
            "INSERT INTO source_publications VALUES (?,?,?,?,?) "
            "ON CONFLICT(plugin_id,context,trading_date,strategy) DO UPDATE SET data=excluded.data",
            (*key, _PUBLICATION.dump_json(value).decode("utf-8")),
        )

    def list_publications(self, tx: ReadTx) -> tuple[tuple[PublicationKey, Publication], ...]:
        rows = read_conn(tx).execute(
            "SELECT plugin_id, context, trading_date, strategy, data "
            "FROM source_publications ORDER BY plugin_id, context, trading_date, strategy"
        )
        return tuple(((row[0], row[1], row[2], row[3]), _PUBLICATION.validate_json(row[4])) for row in rows)
