import json
from dataclasses import asdict, dataclass

from mural.receiving.installation_history import close_installation, find_installation_by_dispatch
from mural.retouch.surfaces import count_surface_modifications, generation_of, read_surface, retire_surface
from mural.storage import Problem, dump_json, issue_id, require_fields, require_id, require_same_request, require_text


@dataclass(frozen=True, slots=True)
class RejectionReceipt:
    rejection_id: str
    request_id: str
    error: str
    message: str

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True, slots=True)
class ReturnReceipt:
    return_id: str
    request_id: str
    dispatch_id: str
    installation_id: str
    piece_id: str

    def as_dict(self):
        return asdict(self)


def initialize_rejection_store(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS rejections (
            request_id TEXT PRIMARY KEY,
            parameters TEXT NOT NULL,
            receipt TEXT NOT NULL
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS return_receipts (
            request_id TEXT PRIMARY KEY,
            parameters TEXT NOT NULL,
            response TEXT NOT NULL
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS return_rejections (
            request_id TEXT PRIMARY KEY,
            parameters TEXT NOT NULL,
            receipt TEXT NOT NULL
        )
    ''')


def find_rejection_receipt(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM rejections WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return RejectionReceipt(**json.loads(row['receipt']))


def store_rejection(conn, bench, request_id, parameters, error):
    receipt = RejectionReceipt(issue_id(bench), request_id, error.code, error.message)
    conn.execute('INSERT INTO rejections VALUES (?, ?, ?)', (request_id, parameters, dump_json(receipt.as_dict())))
    return receipt


def find_return_response(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM return_receipts WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return json.loads(row['response'])


def find_return_rejection(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM return_rejections WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return RejectionReceipt(**json.loads(row['receipt']))


def store_return_rejection(conn, bench, request_id, parameters, error):
    receipt = RejectionReceipt(issue_id(bench), request_id, error.code, error.message)
    conn.execute('INSERT INTO return_rejections VALUES (?, ?, ?)', (
        request_id, parameters, dump_json(receipt.as_dict()),
    ))
    return receipt


def store_return_response(conn, request_id, parameters, response):
    conn.execute('INSERT INTO return_receipts VALUES (?, ?, ?)', (request_id, parameters, dump_json(response)))


def return_installation(conn, bench, body):
    require_fields(body, ('request_id', 'dispatch_id', 'installation_id'))
    request_id = require_id(body['request_id'], 'request_id')
    dispatch_id = require_text(body['dispatch_id'], 'dispatch_id')
    installation_id = require_text(body['installation_id'], 'installation_id')
    parameters = dump_json(body)

    previous = find_return_response(conn, request_id, parameters)
    if previous is not None:
        return 201, previous
    rejected = find_return_rejection(conn, request_id, parameters)
    if rejected is not None:
        return 409, rejected.as_dict()

    conn.execute('SAVEPOINT return_attempt')
    try:
        receipt = _perform_return(conn, bench, request_id, dispatch_id, installation_id)
        response = {'request_id': request_id, 'return_receipt': receipt.as_dict()}
        store_return_response(conn, request_id, parameters, response)
    except Problem as error:
        conn.execute('ROLLBACK TO return_attempt')
        conn.execute('RELEASE return_attempt')
        if error.status != 409:
            raise
        rejection = store_return_rejection(conn, bench, request_id, parameters, error)
        return 409, rejection.as_dict()
    conn.execute('RELEASE return_attempt')
    return 201, response


def _perform_return(conn, bench, request_id, dispatch_id, installation_id):
    installation = find_installation_by_dispatch(conn, dispatch_id)
    if installation is None or installation.installation_id != installation_id:
        raise Problem(409, 'return_scope_conflict', 'No local mounting matches that dispatch and installation.')
    if installation.bench != bench:
        raise Problem(409, 'return_scope_conflict', 'That mounting belongs to another bench.')
    row = conn.execute('SELECT * FROM installations WHERE dispatch_id = ?', (dispatch_id,)).fetchone()
    if row['active'] != 1:
        raise Problem(409, 'return_used', 'That mounting has already been returned.')
    if row['returnable'] != 1:
        raise Problem(409, 'not_returnable', 'The dispatch was not registered for a trial return.')
    used = conn.execute(
        'SELECT 1 FROM installations WHERE piece_id = ? AND return_id IS NOT NULL LIMIT 1',
        (installation.piece_id,),
    ).fetchone()
    if used is not None:
        raise Problem(409, 'return_used', 'This piece has already used its single trial return.')

    surface = read_surface(conn, installation.piece_id)
    if surface.source_version != installation.source_version:
        raise Problem(409, 'return_scope_conflict', 'That working piece does not belong to this mounting.')
    if count_surface_modifications(conn, installation.piece_id, generation_of(installation.initial_version)) > 0:
        raise Problem(409, 'return_modified', 'The mounted tenancy has been edited and cannot be returned.')

    return_id = issue_id(bench)
    close_installation(conn, dispatch_id, return_id)
    retire_surface(conn, installation.piece_id)
    return ReturnReceipt(return_id, request_id, dispatch_id, installation_id, installation.piece_id)
