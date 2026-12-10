from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError
from tests.test_archive import ticket_input


class ArchiveConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Application(Path(self.directory.name) / 'concurrent.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        self.app.dispatch('open-archive-ticket', ticket_input())

    def test_parallel_acceptance_opens_one_inquiry(self):
        def accept(_):
            try:
                return self.app.dispatch('accept-archive-inquiry',
                                         {'ticket': 'ticket-1', 'at': 100})[0]
            except ServiceError as exc:
                return exc.code

        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(accept, range(8)))
        self.assertEqual(outcomes.count('inquiry_open'), 7)
        accepted = [value for value in outcomes if isinstance(value, dict)]
        self.assertEqual(len(accepted), 1)
        self.assertEqual(accepted[0]['seq'], 1)

    def test_accept_and_correction_race_resolves_by_first_committer(self):
        def accept(_):
            try:
                return ('accept', self.app.dispatch(
                    'accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})[0])
            except ServiceError as exc:
                return ('accept', exc.code)

        def correct(_):
            try:
                return ('correct', self.app.dispatch(
                    'correct-archive-ticket',
                    {'ticket': 'ticket-1', 'at': 100, 'exclude_scenarios': ['dup']})[0])
            except ServiceError as exc:
                return ('correct', exc.code)

        with ThreadPoolExecutor(max_workers=4) as pool:
            outcomes = list(pool.map(lambda job: job[0](job[1]),
                                     [(accept, 1), (correct, 1), (accept, 2), (correct, 2)]))
        states = {name for name, _ in outcomes}
        self.assertEqual(states, {'accept', 'correct'})
        view = self.app.dispatch('read-archive-ticket', {'ticket': 'ticket-1'})[0]
        # 先办成的那笔决定最终状态：要么在途等答复，要么更正后仍开着。
        self.assertIn(view['state'], ('awaiting', 'open'))
        if view['state'] == 'awaiting':
            self.assertTrue(any(code == 'inquiry_open' for name, code in outcomes if name == 'correct'))
        else:
            self.assertTrue(any(code == 'inquiry_open' for name, code in outcomes if name == 'accept'))

    def test_idempotent_accept_retry_under_parallel_retries_charges_once(self):
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(
                lambda _: self.app.dispatch('accept-archive-inquiry',
                                            {'ticket': 'ticket-1', 'at': 100}, 'same-accept'),
                range(6)))
        bodies = [body for body, _ in results]
        self.assertEqual({body['seq'] for body in bodies}, {1})
        self.assertEqual(sum(not replayed for _, replayed in results), 1)
        view = self.app.dispatch('read-archive-ticket', {'ticket': 'ticket-1'})[0]
        self.assertEqual(len(view['acceptances']), 1)
        self.assertEqual(view['spent'], 0)  # 费用在答复接件时结算，重试不重复收费。


if __name__ == '__main__':
    unittest.main()
