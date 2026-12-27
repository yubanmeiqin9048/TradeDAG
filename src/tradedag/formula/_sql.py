from __future__ import annotations

from sqlite3 import Connection

from pydantic import TypeAdapter

from tradedag.kernel.tx import ReadTx, WriteTx
from tradedag.platform.db.schema import SchemaComponent
from tradedag.platform.db.tx_runtime import ChangeRule, read_conn, write_conn

from .builtins import BUILTIN_FORMULAS
from .models import Definition, FormulaSnapshot, Preset

_DEFINITION = TypeAdapter(Definition)
_SNAPSHOT = TypeAdapter(FormulaSnapshot)


def _install_formulas_tables(conn: Connection) -> None:
    conn.execute("CREATE TABLE formula_definition(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
    conn.execute("CREATE TABLE formula_snapshot(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, body BLOB NOT NULL)")
    conn.execute(
        "CREATE TABLE formula_preset("
        "formula_id TEXT REFERENCES formula_definition(id), id TEXT, body BLOB NOT NULL, PRIMARY KEY(formula_id,id))"
    )
    conn.executemany(
        "INSERT INTO formula_definition VALUES(?,?)",
        ((definition.formula_id, _DEFINITION.dump_json(definition)) for definition in BUILTIN_FORMULAS),
    )


FORMULAS_SCHEMA = SchemaComponent(
    name="formulas",
    tables=("formula_definition", "formula_snapshot", "formula_preset"),
    indexes=(),
    install=_install_formulas_tables,
    change_rules=(
        ChangeRule("formula_definition", ("body",), ("formulas",)),
        ChangeRule("formula_preset", ("body",), ("formulas",)),
    ),
)


class FormulaStore:
    def list_definitions(self, tx: ReadTx) -> tuple[Definition, ...]:
        conn = read_conn(tx)
        return tuple(
            _DEFINITION.validate_json(row[0]) for row in conn.execute("SELECT body FROM formula_definition ORDER BY id")
        )

    def get_definition(self, tx: ReadTx, formula_id: str) -> Definition | None:
        row = read_conn(tx).execute("SELECT body FROM formula_definition WHERE id=?", (formula_id,)).fetchone()
        return _DEFINITION.validate_json(row[0]) if row is not None else None

    def save_definition(self, tx: WriteTx, definition: Definition) -> None:
        write_conn(tx).execute(
            "INSERT INTO formula_definition VALUES(?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
            (definition.formula_id, _DEFINITION.dump_json(definition)),
        )

    def save_snapshot(self, tx: WriteTx, snapshot: FormulaSnapshot) -> None:
        write_conn(tx).execute(
            "INSERT INTO formula_snapshot VALUES(?,?,?)",
            (snapshot.snapshot_id, snapshot.run_id, _SNAPSHOT.dump_json(snapshot)),
        )

    def get_snapshot(self, tx: ReadTx, snapshot_id: str) -> FormulaSnapshot | None:
        row = read_conn(tx).execute("SELECT body FROM formula_snapshot WHERE id=?", (snapshot_id,)).fetchone()
        return _SNAPSHOT.validate_json(row[0]) if row is not None else None

    def list_presets(self, tx: ReadTx, formula_id: str) -> tuple[Preset, ...]:
        conn = read_conn(tx)
        return tuple(
            Preset.model_validate_json(row[0])
            for row in conn.execute("SELECT body FROM formula_preset WHERE formula_id=? ORDER BY id", (formula_id,))
        )

    def save_preset(self, tx: WriteTx, preset: Preset) -> None:
        write_conn(tx).execute(
            "INSERT INTO formula_preset VALUES(?,?,?) ON CONFLICT(formula_id,id) DO UPDATE SET body=excluded.body",
            (preset.formula_id, preset.preset_id, preset.model_dump_json().encode("utf-8")),
        )

    def delete_preset(self, tx: WriteTx, formula_id: str, preset_id: str) -> Preset | None:
        row = (
            write_conn(tx)
            .execute(
                "DELETE FROM formula_preset WHERE formula_id=? AND id=? RETURNING body",
                (formula_id, preset_id),
            )
            .fetchone()
        )
        return Preset.model_validate_json(row[0]) if row is not None else None
