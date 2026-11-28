import json
from dataclasses import asdict, dataclass

from mural.dispatch.history import find_open_dispatch, mark_dispatch_returned
from mural.retouch.surfaces import reopen_source_surface
from mural.storage import (
    SOURCE_BENCH,
    Problem,
    dump_json,
    issue_id,
    require_fields,
    require_id,
    require_issue_id,
    require_same_request,
)


@dataclass(frozen=True, slots=True)
class ReturnAcceptance:
    request_id: str
    return_id: str
    piece_id: str
    version: str

    def as_dict(self):
        return asdict(self)


@dataclass(frozen=True, slots=True)
class RejectionReceipt:
    rejection_id: str
    request_id: str
    error: str
    message: str

    def as_dict(self):
        return asdict(self)


def initialize_return_store(conn):
    conn.execute('''
        CREATE TABLE IF NOT EXISTS dispatch_returns (
            request_id TEXT PRIMARY KEY,
            parameters TEXT NOT NULL,
            response TEXT NOT NULL
        )
    ''')
    conn.execute('''
        CREATE TABLE IF NOT EXISTS dispatch_return_rejections (
            request_id TEXT PRIMARY KEY,
            parameters TEXT NOT NULL,
            receipt TEXT NOT NULL
        )
    ''')


def find_return_acceptance(conn, request_id, parameters):
    row = conn.execute('SELECT * FROM dispatch_returns WHERE request_id = ?', (request_id,)).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return json.loads(row['response'])


def store_return_acceptance(conn, request_id, parameters, response):
    conn.execute('INSERT INTO dispatch_returns VALUES (?, ?, ?)', (request_id, parameters, dump_json(response)))


def find_acceptance_rejection(conn, request_id, parameters):
    row = conn.execute(
        'SELECT * FROM dispatch_return_rejections WHERE request_id = ?', (request_id,),
    ).fetchone()
    if row is None:
        return None
    require_same_request(row['parameters'], parameters)
    return json.loads(row['receipt'])


def _store_acceptance_rejection(conn, request_id, parameters, error):
    receipt = RejectionReceipt(issue_id('alpha'), request_id, error.code, error.message).as_dict()
    conn.execute('INSERT INTO dispatch_return_rejections VALUES (?, ?, ?)', (
        request_id, parameters, dump_json(receipt),
    ))
    return receipt


def accept_return(conn, bench, body):
    require_fields(body, ('request_id', 'return_receipt'))
    if bench != SOURCE_BENCH:
        raise Problem(409, 'wrong_bench', 'Returns are accepted only at the source bench.')
    request_id = require_id(body['request_id'], 'request_id')
    receipt = body['return_receipt']
    require_fields(receipt, ('return_id', 'dispatch_id', 'installation_id', 'piece_id'), ('request_id',))
    parameters = dump_json(body)

    previous = find_return_acceptance(conn, request_id, parameters)
    if previous is not None:
        return 201, previous
    rejected = find_acceptance_rejection(conn, request_id, parameters)
    if rejected is not None:
        return 409, rejected

    conn.execute('SAVEPOINT acceptance_attempt')
    try:
        response = _perform_acceptance(conn, request_id, receipt, parameters)
    except Problem as error:
        conn.execute('ROLLBACK TO acceptance_attempt')
        conn.execute('RELEASE acceptance_attempt')
        if error.status != 409:
            raise
        return 409, _store_acceptance_rejection(conn, request_id, parameters, error)
    conn.execute('RELEASE acceptance_attempt')
    return 201, response


def _perform_acceptance(conn, request_id, receipt, parameters):
    return_id = require_issue_id(receipt['return_id'], 'beta', 'return_id')
    dispatch_id = require_issue_id(receipt['dispatch_id'], 'alpha', 'dispatch_id')
    piece_id = require_id(receipt['piece_id'], 'piece_id')
    require_issue_id(receipt['installation_id'], 'beta', 'installation_id')

    row = conn.execute('SELECT * FROM dispatches WHERE dispatch_id = ?', (dispatch_id,)).fetchone()
    if row is None:
        raise Problem(409, 'return_scope_conflict', 'That dispatch does not belong to this bench.')
    if row['piece_id'] != piece_id:
        raise Problem(409, 'return_scope_conflict', 'The return receipt names a different piece.')
    if row['returned'] == 1:
        raise Problem(409, 'return_used', 'That dispatch return has already been accepted.')
    open_row = find_open_dispatch(conn, piece_id)
    if open_row is None or open_row.dispatch_id != dispatch_id:
        raise Problem(409, 'return_scope_conflict', 'The return receipt does not match the open dispatch.')

    reopen_source_surface(conn, piece_id)
    mark_dispatch_returned(conn, dispatch_id)
    response = ReturnAcceptance(request_id, return_id, piece_id, _current_version(conn, piece_id)).as_dict()
    store_return_acceptance(conn, request_id, parameters, response)
    return response


def _current_version(conn, piece_id):
    row = conn.execute('SELECT bench, generation FROM surfaces WHERE piece_id = ?', (piece_id,)).fetchone()
    return f"{row['bench']}:{piece_id}:{row['generation']}"
