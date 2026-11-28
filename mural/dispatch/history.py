import json
from dataclasses import asdict, dataclass

from mural.storage import Problem, dump_json, require_same_request


@dataclass(frozen=True, slots=True)
class DispatchReceipt:
    request_id: str
    dispatch_id: str
    dispatch: dict

    def as_dict(self):
        return asdict(self)


def initialize_dispatch_store(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS dispatches (
            dispatch_id TEXT PRIMARY KEY,
            piece_id TEXT NOT NULL,
            request_id TEXT NOT NULL UNIQUE,
            parameters TEXT NOT NULL,
            original TEXT NOT NULL,
            returnable INTEGER NOT NULL DEFAULT 0 CHECK (returnable IN (0, 1)),
            returned INTEGER NOT NULL DEFAULT 0 CHECK (returned IN (0, 1))
        )
    ''')
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(dispatches)')}
    definition = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'dispatches'").fetchone()['sql']
    if 'returned' not in columns or 'piece_id TEXT NOT NULL UNIQUE' in definition:
        _rebuild_dispatch_table(conn)


def _rebuild_dispatch_table(conn):
    conn.execute('''
        CREATE TABLE dispatches_rebuilt (
            dispatch_id TEXT PRIMARY KEY,
            piece_id TEXT NOT NULL,
            request_id TEXT NOT NULL UNIQUE,
            parameters TEXT NOT NULL,
            original TEXT NOT NULL,
            returnable INTEGER NOT NULL DEFAULT 0 CHECK (returnable IN (0, 1)),
            returned INTEGER NOT NULL DEFAULT 0 CHECK (returned IN (0, 1))
        )
    ''')
    conn.execute('''
        INSERT INTO dispatches_rebuilt (dispatch_id, piece_id, request_id, parameters, original)
        SELECT dispatch_id, piece_id, request_id, parameters, original FROM dispatches
    ''')
    conn.execute('DROP TABLE dispatches')
    conn.execute('ALTER TABLE dispatches_rebuilt RENAME TO dispatches')


def _receipt(row):
    return DispatchReceipt(row['request_id'], row['dispatch_id'], json.loads(row['original']))


def find_dispatch_receipt(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM dispatches WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return _receipt(row)


def find_open_dispatch(conn, piece_id):
    row = conn.execute(
        'SELECT * FROM dispatches WHERE piece_id = ? AND returned = 0 ORDER BY rowid DESC LIMIT 1', (piece_id,),
    ).fetchone()
    return _receipt(row) if row is not None else None


def piece_has_returned_dispatch(conn, piece_id):
    return conn.execute(
        'SELECT 1 FROM dispatches WHERE piece_id = ? AND returned = 1 LIMIT 1', (piece_id,),
    ).fetchone() is not None


def read_dispatch(conn, dispatch_id):
    row = conn.execute('SELECT * FROM dispatches WHERE dispatch_id = ?', (dispatch_id,)).fetchone()
    if row is None:
        raise Problem(404, 'dispatch_not_found', 'No local dispatch has that number.')
    return _receipt(row)


def store_dispatch(conn, piece_id, parameters, receipt, *, returnable=False):
    conn.execute('''
        INSERT INTO dispatches (dispatch_id, piece_id, request_id, parameters, original, returnable)
        VALUES (?, ?, ?, ?, ?, ?)
    ''', (
        receipt.dispatch_id, piece_id, receipt.request_id, parameters,
        dump_json(receipt.dispatch), 1 if returnable else 0,
    ))


def mark_dispatch_returned(conn, dispatch_id):
    update = conn.execute('UPDATE dispatches SET returned = 1 WHERE dispatch_id = ? AND returned = 0', (dispatch_id,))
    if update.rowcount != 1:
        raise Problem(409, 'return_conflict', 'The dispatch has already been returned.')
