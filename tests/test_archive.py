from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain import workflow
from service.errors import ServiceError


def ticket_input(ticket='ticket-1', **overrides):
    data = {
        'ticket': ticket,
        'copies': ['a', 'b'],
        'scenarios': [
            {'scenario': 'dup', 'weight': 8, 'groups': [['a', 'b']], 'statuses': ['received']},
            {'scenario': 'indep_recv', 'weight': 1, 'groups': [['a'], ['b']],
             'statuses': ['received', 'received']},
            {'scenario': 'indep_split', 'weight': 1, 'groups': [['a'], ['b']],
             'statuses': ['received', 'declined']},
        ],
        'questions': [
            {'question': 'seal', 'fee': 1, 'copies': ['a'], 'answers': [
                {'answer': 'same', 'scenarios': ['dup']},
                {'answer': 'different', 'scenarios': ['indep_recv', 'indep_split']}]},
            {'question': 'roll', 'fee': 3, 'copies': ['a', 'b'], 'answers': [
                {'answer': 'd', 'scenarios': ['dup']},
                {'answer': 'r', 'scenarios': ['indep_recv']},
                {'answer': 's', 'scenarios': ['indep_split']}]},
        ],
        'max_cap': 4,
    }
    data.update(overrides)
    return data


class ArchiveTicketTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Application(Path(self.directory.name) / 'archive.db', workflow.configure,
                               workflow.ACTIONS, workflow.REPLAY_ACTIONS)

    def call(self, action, data, request_id=None):
        return self.app.dispatch(action, data, request_id)[0]

    def test_open_ticket_returns_cap_table_and_next_question(self):
        opened = self.call('open-archive-ticket', ticket_input())
        self.assertEqual(opened['state'], 'open')
        self.assertEqual(opened['min_worst'], 3)
        self.assertEqual(opened['min_average'], {'num': 8, 'den': 5})
        self.assertEqual([row['resolvable'] for row in opened['cap_table']],
                         [False, False, False, True, True])
        # 默认问法取平均最省的骑缝章。
        self.assertEqual(opened['next']['question'], 'seal')
        self.assertEqual(opened['next']['fee'], 1)

    def test_full_inquiry_flow_resolves_when_endpoints_agree(self):
        self.call('open-archive-ticket', ticket_input())
        accepted = self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        self.assertEqual((accepted['seq'], accepted['question'], accepted['fee']), (1, 'seal', 1))
        # 向老板承诺的最贵一批费用 = 本笔费用 + 剩余最坏路径 3。
        self.assertEqual(accepted['cap'], 4)
        answered = self.call('answer-archive-inquiry',
                             {'ticket': 'ticket-1', 'seq': 1, 'at': 101, 'answer': 'same'})
        self.assertEqual(answered['state'], 'resolved')
        self.assertEqual(answered['spent'], 1)
        self.assertEqual(answered['receipt_ratio'],
                         {'minimum': {'num': 1, 'den': 1}, 'maximum': {'num': 1, 'den': 1}})
        view = self.call('read-archive-ticket', {'ticket': 'ticket-1'})
        self.assertEqual(view['state'], 'resolved')
        self.assertEqual(len(view['acceptances']), 1)

    def test_follow_up_question_after_partial_answer(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        answered = self.call('answer-archive-inquiry',
                             {'ticket': 'ticket-1', 'seq': 1, 'at': 101, 'answer': 'different'})
        self.assertEqual(answered['state'], 'open')
        self.assertEqual(answered['spent'], 1)
        # 剩余两情形收件比例区间 1/2..1，尚未结单；下一笔只能调全卷。
        self.assertEqual(answered['next']['question'], 'roll')
        accepted = self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 102})
        self.assertEqual((accepted['seq'], accepted['fee'], accepted['cap']), (2, 3, 3))
        finished = self.call('answer-archive-inquiry',
                             {'ticket': 'ticket-1', 'seq': 2, 'at': 103, 'answer': 's'})
        self.assertEqual(finished['state'], 'resolved')
        self.assertEqual(finished['spent'], 4)
        self.assertEqual(finished['receipt_ratio']['minimum'], {'num': 1, 'den': 2})

    def test_acceptance_retry_does_not_charge_twice_and_reads_back(self):
        self.call('open-archive-ticket', ticket_input())
        first = self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100}, 'acc-1')
        replay = self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100}, 'acc-1')
        self.assertEqual(replay, first)
        self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                             'at': 101, 'answer': 'same'})
        # 凭接件号回读：联号、费用、承诺的最贵一批费用都在。
        view = self.call('read-archive-ticket', {'ticket': 'ticket-1'})
        record, = view['acceptances']
        self.assertEqual(record['copies'], ['a'])
        self.assertEqual((record['fee'], record['cap'], record['answer']), (1, 4, 'same'))
        # 同一接件号换答复要冲突。
        with self.assertRaises(ServiceError) as raised:
            self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                                 'at': 104, 'answer': 'different'})
        self.assertEqual(raised.exception.code, 'answer_conflict')

    def test_unknown_answer_is_rejected_without_charging(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        with self.assertRaises(ServiceError) as raised:
            self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                                 'at': 101, 'answer': 'nonsense'})
        self.assertEqual(raised.exception.status, 422)
        view = self.call('read-archive-ticket', {'ticket': 'ticket-1'})
        self.assertEqual(view['state'], 'awaiting')
        self.assertEqual(view['spent'], 0)

    def test_answer_matching_no_remaining_scenario_halts_the_ticket(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                             'at': 101, 'answer': 'different'})
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 102})
        # roll 的答复 d 只对应 dup，已被上一步排除，答复与剩余记录对不上。
        halted = self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 2,
                                                      'at': 103, 'answer': 'd'})
        self.assertEqual(halted['state'], 'halted')
        with self.assertRaises(ServiceError) as raised:
            self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 104})
        self.assertEqual(raised.exception.code, 'ticket_closed')

    def test_late_correction_excludes_scenarios_but_keeps_original_weights(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                             'at': 101, 'answer': 'different'})
        corrected = self.call('correct-archive-ticket',
                              {'ticket': 'ticket-1', 'at': 102, 'exclude_scenarios': ['indep_recv']})
        self.assertEqual(corrected['state'], 'resolved')
        self.assertEqual(corrected['remaining_scenarios'], ['indep_split'])
        self.assertEqual(corrected['receipt_ratio']['minimum'], {'num': 1, 'den': 2})
        # 已花的 1 元仍计入账单。
        self.assertEqual(corrected['spent'], 1)

    def test_correction_is_blocked_while_an_inquiry_is_open(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        with self.assertRaises(ServiceError) as raised:
            self.call('correct-archive-ticket',
                      {'ticket': 'ticket-1', 'at': 101, 'exclude_scenarios': ['dup']})
        self.assertEqual(raised.exception.code, 'inquiry_open')

    def test_spent_money_counts_against_every_cap(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 1,
                                             'at': 101, 'answer': 'different'})
        view = self.call('read-archive-ticket', {'ticket': 'ticket-1'})
        self.assertEqual(view['spent'], 1)
        # 第二笔接件费 3 元，cap 只承诺剩余路径（不含已花的 1 元）。
        accepted = self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 102})
        self.assertEqual(accepted['cap'], 3)

    def test_negotiated_limits_are_recorded_and_guide_every_question(self):
        opened = self.call('open-archive-ticket',
                           ticket_input(boss_cap=4, accountant_cap=2))
        self.assertTrue(opened['negotiation']['feasible'])
        self.assertEqual(opened['negotiation']['question'], 'seal')
        self.assertEqual(opened['next']['question'], 'seal')
        view = self.call('read-archive-ticket', {'ticket': 'ticket-1'})
        self.assertEqual(view['chosen_policy'], 'seal')

    def test_infeasible_negotiation_reports_both_overages(self):
        opened = self.call('open-archive-ticket',
                           ticket_input(boss_cap=2, accountant_cap=2))
        negotiation = opened['negotiation']
        self.assertFalse(negotiation['feasible'])
        self.assertEqual(negotiation['boss_overage'], 1)
        self.assertEqual(negotiation['accountant_overage'], {'num': 1, 'den': 1})

    def test_ticket_survives_application_restart(self):
        self.call('open-archive-ticket', ticket_input())
        self.call('accept-archive-inquiry', {'ticket': 'ticket-1', 'at': 100})
        restarted = Application(Path(self.directory.name) / 'archive.db', workflow.configure,
                                workflow.ACTIONS, workflow.REPLAY_ACTIONS)
        view = restarted.dispatch('read-archive-ticket', {'ticket': 'ticket-1'})[0]
        self.assertEqual(view['state'], 'awaiting')
        record, = view['acceptances']
        self.assertEqual((record['question'], record['fee'], record['cap']), ('seal', 1, 4))

    def test_duplicate_ticket_number_is_conflict(self):
        self.call('open-archive-ticket', ticket_input())
        with self.assertRaises(ServiceError) as raised:
            self.call('open-archive-ticket', ticket_input())
        self.assertEqual(raised.exception.code, 'ticket_exists')

    def test_unknown_ticket_and_acceptance_are_404(self):
        with self.assertRaises(ServiceError) as raised:
            self.call('read-archive-ticket', {'ticket': 'missing'})
        self.assertEqual(raised.exception.status, 404)
        self.call('open-archive-ticket', ticket_input())
        with self.assertRaises(ServiceError) as raised:
            self.call('answer-archive-inquiry', {'ticket': 'ticket-1', 'seq': 9,
                                                 'at': 1, 'answer': 'same'})
        self.assertEqual(raised.exception.code, 'unknown_acceptance')

    def test_ticket_already_resolved_at_open_needs_no_inquiry(self):
        data = {
            'ticket': 'ticket-clear', 'max_cap': 1,
            'copies': ['a'],
            'scenarios': [{'scenario': 's1', 'weight': 2, 'groups': [['a']],
                           'statuses': ['received']}],
            'questions': [{'question': 'q', 'fee': 1, 'copies': ['a'],
                           'answers': [{'answer': 'x', 'scenarios': ['s1']}]}],
        }
        opened = self.call('open-archive-ticket', data)
        self.assertEqual(opened['next'], None)
        self.assertTrue(all(row['resolvable'] for row in opened['cap_table']))
        with self.assertRaises(ServiceError) as raised:
            self.call('accept-archive-inquiry', {'ticket': 'ticket-clear', 'at': 1})
        self.assertEqual(raised.exception.code, 'ticket_closed')
        view = self.call('read-archive-ticket', {'ticket': 'ticket-clear'})
        self.assertEqual(view['state'], 'resolved')


if __name__ == '__main__':
    unittest.main()
