from threading import Barrier, Thread

from tests.dual_bench import ALPHA, BETA, PIECE, FlowCase


RETURN_PATH = '/benches/beta/returns'
ACCEPT_PATH = '/dispatch-returns'


class TrialReturnTests(FlowCase):
    def setup_trial(self, *, returnable=True, slot='wall-left', dispatch_id=None, install_id=None):
        bottom = self.stroke()
        top = self.stroke(layer='finish', color='yellow')
        confirmed = self.proof()
        body = self.dispatch_body(confirmed)
        body['request_id'] = dispatch_id or body['request_id']
        body['returnable'] = returnable
        release = self.post(ALPHA, '/dispatches', body)
        install_body = {'request_id': install_id or self.request_id(), 'slot': slot, 'dispatch': release['dispatch']}
        installed = self.post(BETA, f'/benches/{BETA}/installations', install_body)
        return bottom, top, confirmed, release, installed, install_body

    def return_body(self, release, installed, request_id='ret-1'):
        return {'request_id': request_id, 'dispatch_id': release['dispatch_id'],
                'installation_id': installed['installation_id']}

    def return_piece(self, release, installed, request_id='ret-1', expected=201):
        return self.post(BETA, RETURN_PATH, self.return_body(release, installed, request_id), expected)

    def accept(self, returned, request_id='acc-1', expected=201, receipt=None):
        body = {'request_id': request_id, 'return_receipt': receipt or returned['return_receipt']}
        return self.post(ALPHA, ACCEPT_PATH, body, expected)

    def test_returnable_round_trip_and_ordinary_resend(self):
        bottom, top, confirmed, release, installed, install_body = self.setup_trial()
        self.assertTrue(release['dispatch']['returnable'])
        self.assertEqual(installed['initial_version'], f'{BETA}:{PIECE}:1')
        returned = self.return_piece(release, installed)
        self.assertEqual(returned['request_id'], 'ret-1')
        receipt = returned['return_receipt']
        self.assertEqual(receipt['dispatch_id'], release['dispatch_id'])
        self.assertEqual(receipt['installation_id'], installed['installation_id'])
        self.assertEqual(receipt['piece_id'], PIECE)
        self.assertTrue(receipt['return_id'].startswith(f'{BETA}:'))
        # beta no longer knows the current piece
        self.get(BETA, f'/pieces/{PIECE}', 404)
        # alpha stays closed until the return is accepted
        self.assertFalse(self.piece()['editable'])

        accepted = self.accept(returned)
        self.assertEqual(accepted['return_id'], receipt['return_id'])
        self.assertEqual(accepted['piece_id'], PIECE)
        restored = self.piece()
        self.assertTrue(restored['editable'])
        self.assertNotEqual(restored['version'], confirmed['version'])
        self.assertEqual(restored['version'], accepted['version'])
        # original marks and marks identity survive restoration
        self.assertEqual(len(restored['marks']), 2)
        self.assertIn(top['mark_id'], {mark['mark_id'] for mark in restored['marks']})
        self.assertIn(bottom['mark_id'], {mark['mark_id'] for mark in restored['marks']})

        # repair then ordinary resend; a trial resend request is downgraded
        repair = self.stroke(x=1, color='yellow')
        new_proof = self.proof()
        resend_body = self.dispatch_body(new_proof)
        resend_body['returnable'] = True
        resent = self.post(ALPHA, '/dispatches', resend_body)
        self.assertFalse(resent['dispatch']['returnable'])
        remounted = self.post(BETA, f'/benches/{BETA}/installations',
                              {'request_id': self.request_id(), 'slot': 'wall-left', 'dispatch': resent['dispatch']})
        self.assertNotEqual(remounted['initial_version'], installed['initial_version'])
        # the old tenancy's working version cannot make its first write
        self.post(BETA, f'/benches/{BETA}/strokes', {
            'piece_id': PIECE, 'version': installed['initial_version'], 'request_id': self.request_id(),
            'x': 0, 'y': 1, 'layer': 'base', 'action': 'paint', 'color': 'blue',
        }, 409)
        # alpha is closed after the ordinary resend
        self.assertFalse(self.piece()['editable'])

    def test_same_color_hidden_repaint_blocks_return(self):
        _, _, confirmed, release, installed, _ = self.setup_trial()
        hidden = self.stroke(BETA, color='blue')  # repaint hidden bottom under the yellow top
        self.assertTrue(hidden['changed'])
        self.assertEqual(self.proof(BETA, comparison_id=confirmed['proof_id'])['changes'], [])
        rejection = self.return_piece(release, installed, expected=409)
        self.assertEqual(rejection['error'], 'return_modified')
        self.assertEqual(self.piece(BETA)['version'], hidden['version'])

    def test_add_then_clear_blocks_return(self):
        _, _, _, release, installed, _ = self.setup_trial()
        added = self.stroke(BETA, x=1, color='yellow')
        cleared = self.stroke(BETA, x=1, color=None)
        self.assertTrue(cleared['changed'])
        self.assertNotEqual(cleared['version'], installed['initial_version'])
        rejection = self.return_piece(release, installed, expected=409)
        self.assertEqual(rejection['error'], 'return_modified')
    def test_empty_clear_does_not_block_return(self):
        _, _, _, release, installed, _ = self.setup_trial()
        empty = self.stroke(BETA, x=1, color=None)
        self.assertFalse(empty['changed'])
        self.return_piece(release, installed)

    def test_ordinary_dispatch_cannot_return(self):
        _, _, _, release, installed, _ = self.setup_trial(returnable=False)
        self.assertFalse(release['dispatch']['returnable'])
        rejection = self.return_piece(release, installed, expected=409)
        self.assertEqual(rejection['error'], 'not_returnable')

    def test_return_scope_and_one_trial(self):
        _, _, _, release, installed, _ = self.setup_trial()
        wrong_id = self.return_body(release, installed, request_id='bad-scope')
        wrong_id['installation_id'] = f'{BETA}:' + '0' * 32
        self.assertEqual(self.post(BETA, RETURN_PATH, wrong_id, 409)['error'], 'return_scope_conflict')
        self.assertEqual(self.return_piece(release, installed)['return_receipt']['dispatch_id'],
                         release['dispatch_id'])
        # a second return on the same tenancy conflicts
        second = self.return_body(release, installed, request_id='ret-2')
        self.assertEqual(self.post(BETA, RETURN_PATH, second, 409)['error'], 'return_used')

    def test_replays_survive_beta_restart(self):
        _, _, _, release, installed, install_body = self.setup_trial()
        returned = self.return_piece(release, installed)
        self.return_piece(release, installed)  # same parameters -> same response
        self.benches.reopen(BETA)
        self.assertEqual(self.return_piece(release, installed), returned)
        conflict = self.return_body(release, installed)
        conflict['installation_id'] = f'{BETA}:' + '1' * 32
        self.assertIn(self.post(BETA, RETURN_PATH, conflict, 409)['error'], {'request_conflict'})
        # the original installation receipt still replays
        self.assertEqual(self.post(BETA, f'/benches/{BETA}/installations', install_body), installed)

    def test_acceptance_works_while_beta_down_and_replays(self):
        _, _, _, release, installed, _ = self.setup_trial()
        returned = self.return_piece(release, installed)
        self.benches.stop(BETA)
        accepted = self.accept(returned)
        self.benches.reopen(ALPHA)
        self.accept(returned)  # same parameters -> same response
        self.assertEqual(self.accept(returned), accepted)

    def test_return_receipt_cannot_restore_a_new_tenancy(self):
        bottom, top, confirmed, release, installed, _ = self.setup_trial()
        returned = self.return_piece(release, installed)
        self.accept(returned)
        self.stroke(x=1, color='yellow')
        new_proof = self.proof()
        resent = self.post(ALPHA, '/dispatches', {
            'request_id': self.request_id(), 'piece_id': PIECE, 'proof_id': new_proof['proof_id'],
            'destination_bench': BETA,
        })
        self.post(BETA, f'/benches/{BETA}/installations',
                  {'request_id': self.request_id(), 'slot': 'wall-left', 'dispatch': resent['dispatch']})
        # the spent return receipt cannot reopen the freshly dispatched piece
        self.accept(returned, request_id='acc-2', expected=409)
        self.assertFalse(self.piece()['editable'])

    def test_renumbered_old_package_is_refused(self):
        _, _, _, release, installed, _ = self.setup_trial()
        self.return_piece(release, installed)
        renumbered = dict(release['dispatch'])
        renumbered['dispatch_id'] = f'{ALPHA}:' + '2' * 32
        rejection = self.post(BETA, f'/benches/{BETA}/installations',
                              {'request_id': self.request_id(), 'slot': 'wall-right', 'dispatch': renumbered}, 409)
        self.assertEqual(rejection['error'], 'stale_dispatch')
        # the freed slot accepts the replay of the original installation while it is still open
        self.assertEqual(self.post(BETA, f'/benches/{BETA}/installations', {
            'request_id': installed['request_id'], 'slot': 'wall-left', 'dispatch': release['dispatch'],
        }), installed)

    def test_old_dispatch_install_and_proof_read_back(self):
        bottom, top, confirmed, release, installed, _ = self.setup_trial()
        returned = self.return_piece(release, installed)
        self.accept(returned)
        self.assertEqual(self.get(ALPHA, f'/dispatches/{release["dispatch_id"]}'), release)
        self.assertEqual(self.get(BETA, f'/benches/{BETA}/installations/{release["dispatch_id"]}'), installed)
        self.assertEqual(self.get(ALPHA, f'/proofs/{confirmed["proof_id"]}'), confirmed)
        self.assertEqual(self.get(BETA, f'/proofs/{confirmed["proof_id"]}'), confirmed)

    def test_old_tenancy_first_write_conflicts(self):
        _, _, _, release, installed, _ = self.setup_trial()
        returned = self.return_piece(release, installed)
        self.accept(returned)
        self.stroke(x=1, color='yellow')
        new_proof = self.proof()
        resent = self.post(ALPHA, '/dispatches', {'request_id': self.request_id(), 'piece_id': PIECE,
                                                  'proof_id': new_proof['proof_id'], 'destination_bench': BETA})
        remounted = self.post(BETA, f'/benches/{BETA}/installations',
                              {'request_id': self.request_id(), 'slot': 'wall-left', 'dispatch': resent['dispatch']})
        self.assertNotEqual(remounted['initial_version'], installed['initial_version'])
        # the new tenancy is live, so a stale first write with the old version is refused
        rejection = self.post(BETA, f'/benches/{BETA}/strokes', {
            'piece_id': PIECE, 'version': installed['initial_version'], 'request_id': self.request_id(),
            'x': 0, 'y': 1, 'layer': 'base', 'action': 'paint', 'color': 'blue',
        }, 409)
        self.assertEqual(rejection['error'], 'stale_version')

    def test_return_and_first_edit_race_resolves_once(self):
        from tests.dual_bench import DualBench
        for _ in range(8):
            with self.subTest(), DualBench() as benches:
                return_status, edit_status, piece_present = self.race_once(benches)
                self.assertIn(return_status, (201, 409))
                self.assertIn(edit_status, (201, 409))
                # exactly one of the conflicting operations succeeds
                self.assertNotEqual(return_status, edit_status)
                if return_status == 201:
                    self.assertEqual(edit_status, 409)
                    self.assertFalse(piece_present)
                else:
                    self.assertEqual(edit_status, 201)
                    self.assertTrue(piece_present)

    def race_once(self, benches):
        _, _, _, release, installed, _ = self.stage_on(benches)
        barrier = Barrier(2)
        results = {}

        def attempt(key, bench, path, body):
            barrier.wait()
            results[key] = benches.post(bench, path, body)

        edit_body = {'request_id': 'race-edit', 'piece_id': PIECE, 'version': installed['initial_version'],
                     'x': 1, 'y': 0, 'layer': 'base', 'action': 'paint', 'color': 'yellow'}
        threads = [
            Thread(target=attempt, args=('return', BETA, RETURN_PATH, self.return_body(release, installed, 'race-ret'))),
            Thread(target=attempt, args=('edit', BETA, f'/benches/{BETA}/strokes', edit_body)),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        piece_present = benches.get(BETA, f'/pieces/{PIECE}')[0] == 200
        return results['return'][0], results['edit'][0], piece_present

    def stage_on(self, benches):
        def post(bench, path, body):
            status, reply = benches.post(bench, path, body)
            if status != 201:
                raise AssertionError((bench, path, status, reply))
            return reply

        start = benches.get(ALPHA, f'/pieces/{PIECE}')[1]
        bottom = post(ALPHA, '/benches/alpha/strokes', {
            'request_id': 'blue', 'piece_id': PIECE, 'version': start['version'],
            'x': 0, 'y': 0, 'layer': 'base', 'action': 'paint', 'color': 'blue'})
        top = post(ALPHA, '/benches/alpha/strokes', {
            'request_id': 'yellow', 'piece_id': PIECE, 'version': bottom['version'],
            'x': 0, 'y': 0, 'layer': 'finish', 'action': 'paint', 'color': 'yellow'})
        confirmed = post(ALPHA, f'/pieces/{PIECE}/proofs', {'version': top['version']})
        release = post(ALPHA, '/dispatches', {
            'request_id': 'trial-send', 'piece_id': PIECE, 'proof_id': confirmed['proof_id'],
            'destination_bench': BETA, 'returnable': True})
        installed = post(BETA, f'/benches/{BETA}/installations', {
            'request_id': 'trial-mount', 'slot': 'wall-left', 'dispatch': release['dispatch']})
        return bottom, top, confirmed, release, installed, None
