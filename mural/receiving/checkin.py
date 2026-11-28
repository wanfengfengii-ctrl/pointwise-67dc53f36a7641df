from mural.dispatch.codec import decode_dispatch_package
from mural.receiving.installation_history import (
    find_active_installation_by_piece,
    find_installation_by_dispatch,
    find_installation_by_slot,
)
from mural.retouch.surfaces import find_surface
from mural.storage import DESTINATION_BENCH, SOURCE_BENCH, Problem


def check_installation_request(conn, bench, requested_bench, raw_package, slot):
    if requested_bench != bench or bench != DESTINATION_BENCH:
        raise Problem(409, 'wrong_bench', 'This request is addressed to a different receiving bench.')
    package = decode_dispatch_package(raw_package)
    if package.source_bench != SOURCE_BENCH or package.destination_bench != bench:
        raise Problem(409, 'wrong_bench', 'The dispatch does not specify this receiving route.')
    if find_installation_by_dispatch(conn, package.dispatch_id) is not None:
        raise Problem(409, 'dispatch_already_installed', 'The dispatch has already been installed.')
    if _reuses_returned_tenancy(conn, package):
        raise Problem(409, 'stale_dispatch', 'This package repeats a tenancy that was already returned.')
    if find_installation_by_slot(conn, slot) is not None:
        raise Problem(409, 'occupied_slot', 'The requested slot already holds a piece.')
    if find_active_installation_by_piece(conn, package.piece_id) is not None:
        raise Problem(409, 'piece_already_installed', 'That piece is already mounted in another slot.')
    return package


def _reuses_returned_tenancy(conn, package):
    # A returned tenancy's old package may be renumbered or sent to another
    # slot, but its source working version and confirmed proof are spent.
    prior = conn.execute(
        'SELECT 1 FROM installations WHERE piece_id = ? AND source_version = ? LIMIT 1',
        (package.piece_id, package.source_version),
    ).fetchone()
    if prior is not None:
        return True
    surface = find_surface(conn, package.piece_id)
    return surface is not None and surface.retired and surface.source_version == package.source_version

