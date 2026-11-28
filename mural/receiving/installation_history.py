import json
from dataclasses import asdict, dataclass

from mural.storage import dump_json, require_same_request


@dataclass(frozen=True, slots=True)
class InstallationReceipt:
    installation_id: str
    request_id: str
    dispatch_id: str
    piece_id: str
    bench: str
    slot: str
    source_version: str
    initial_version: str

    def as_dict(self):
        return asdict(self)


def initialize_installation_store(conn):
    definition = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'installations'").fetchone()
    if definition is not None and _legacy_installation_schema(definition['sql']):
        _rebuild_installation_table(conn)
    conn.execute('''
        CREATE TABLE IF NOT EXISTS installations (
            dispatch_id TEXT PRIMARY KEY,
            installation_id TEXT UNIQUE,
            request_id TEXT NOT NULL UNIQUE,
            slot TEXT NOT NULL,
            piece_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            receipt TEXT NOT NULL,
            source_version TEXT,
            returnable INTEGER NOT NULL DEFAULT 0 CHECK (returnable IN (0, 1)),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            return_id TEXT
        )
    ''')
    columns = {row['name'] for row in conn.execute('PRAGMA table_info(installations)')}
    if 'installation_id' not in columns:
        conn.execute('ALTER TABLE installations ADD COLUMN installation_id TEXT')
        conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS installations_installation_id ON installations(installation_id)')
    if 'source_version' not in columns:
        conn.execute('ALTER TABLE installations ADD COLUMN source_version TEXT')
    if 'returnable' not in columns:
        conn.execute('ALTER TABLE installations ADD COLUMN returnable INTEGER NOT NULL DEFAULT 0')
    if 'active' not in columns:
        conn.execute('ALTER TABLE installations ADD COLUMN active INTEGER NOT NULL DEFAULT 1')
    if 'return_id' not in columns:
        conn.execute('ALTER TABLE installations ADD COLUMN return_id TEXT')
    conn.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS installations_active_slot
        ON installations(slot) WHERE active = 1
    ''')
    conn.execute('''
        CREATE UNIQUE INDEX IF NOT EXISTS installations_active_piece
        ON installations(piece_id) WHERE active = 1
    ''')


def _legacy_installation_schema(definition):
    normalized = ' '.join(definition.split()).upper()
    return 'SLOT TEXT NOT NULL UNIQUE' in normalized or 'PIECE_ID TEXT NOT NULL UNIQUE' in normalized


def _rebuild_installation_table(conn):
    # A slot or piece is now reusable once its tenancy is returned, so the old
    # table wide UNIQUE constraints must give way to partial active indexes.
    existing = {row['name'] for row in conn.execute('PRAGMA table_info(installations)')}
    conn.execute('''
        CREATE TABLE installations_rebuilt (
            dispatch_id TEXT PRIMARY KEY,
            installation_id TEXT UNIQUE,
            request_id TEXT NOT NULL UNIQUE,
            slot TEXT NOT NULL,
            piece_id TEXT NOT NULL,
            parameters TEXT NOT NULL,
            receipt TEXT NOT NULL,
            source_version TEXT,
            returnable INTEGER NOT NULL DEFAULT 0 CHECK (returnable IN (0, 1)),
            active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
            return_id TEXT
        )
    ''')
    conn.execute(f'''
        INSERT INTO installations_rebuilt
            (dispatch_id, installation_id, request_id, slot, piece_id, parameters, receipt, source_version,
             returnable, active, return_id)
        SELECT dispatch_id, {_column_or_default(existing, 'installation_id', 'NULL')}, request_id, slot, piece_id,
               parameters, receipt, {_column_or_default(existing, 'source_version', 'NULL')},
               {_column_or_default(existing, 'returnable', '0')},
               {_column_or_default(existing, 'active', '1')},
               {_column_or_default(existing, 'return_id', 'NULL')}
        FROM installations
    ''')
    conn.execute('DROP TABLE installations')
    conn.execute('ALTER TABLE installations_rebuilt RENAME TO installations')


def _column_or_default(existing, name, default):
    return name if name in existing else default


def _receipt(row):
    return InstallationReceipt(**json.loads(row['receipt'])) if row is not None else None


def find_installation_receipt(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM installations WHERE request_id = ?', (request_id,)).fetchone()
    if row is not None:
        require_same_request(row['parameters'], parameters)
    return _receipt(row)


def find_installation_by_dispatch(conn, dispatch_id):
    row = conn.execute('SELECT * FROM installations WHERE dispatch_id = ?', (dispatch_id,)).fetchone()
    return _receipt(row)


def find_installation_by_id(conn, installation_id):
    row = conn.execute('SELECT * FROM installations WHERE installation_id = ?', (installation_id,)).fetchone()
    return _receipt(row)


def find_installation_row_by_dispatch(conn, dispatch_id):
    return conn.execute('SELECT * FROM installations WHERE dispatch_id = ?', (dispatch_id,)).fetchone()


def find_installation_by_slot(conn, slot):
    row = conn.execute('SELECT * FROM installations WHERE slot = ? AND active = 1', (slot,)).fetchone()
    return _receipt(row)


def find_active_installation_by_piece(conn, piece_id):
    row = conn.execute('SELECT * FROM installations WHERE piece_id = ? AND active = 1', (piece_id,)).fetchone()
    return _receipt(row)


def store_installation(conn, parameters, receipt, *, returnable=False):
    conn.execute('''
        INSERT INTO installations
            (dispatch_id, installation_id, request_id, slot, piece_id, parameters, receipt,
             source_version, returnable, active)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
    ''', (
        receipt.dispatch_id, receipt.installation_id, receipt.request_id, receipt.slot, receipt.piece_id,
        parameters, dump_json(receipt.as_dict()), receipt.source_version, 1 if returnable else 0,
    ))


def close_installation(conn, dispatch_id, return_id):
    update = conn.execute(
        'UPDATE installations SET active = 0, return_id = ? WHERE dispatch_id = ? AND active = 1',
        (return_id, dispatch_id),
    )
    if update.rowcount != 1:
        raise RuntimeError('installation was already closed')
