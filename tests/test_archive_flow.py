"""端到端：联级上报的原联+抄件经 schema 3 折叠后再进入预约入口排序。"""
import unittest

from service.domain import strategy
from tests.test_operator import OperatorSetup


class DistinctQuoteFlowTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()

    def feed_schema3(self, key, payload):
        scope = self.request['scope']
        self.invoke('bind', {'scope': scope, 'key': key, 'expected_generation': 0, 'at': 90})
        return self.invoke('observe', {'scope': scope, 'key': key, 'generation': 1,
                                       'sequence': 1, 'schema': 3, 'at': 100, 'payload': payload})

    def test_duplicate_counterfoils_flow_through_ingest_and_ranking(self):
        # 柜面报出 3 联：原联与收件联抄件是同一张报价（已收件），另一张被谢绝。
        payload = {'sent': 3, 'received': 2, 'declined': 1, 'awaiting': 0, 'expired': 0,
                   'groups': [['original', 'receipt-copy'], ['other-guest']],
                   'statuses': ['received', 'declined']}
        recorded = self.feed_schema3(self.base, payload)
        self.assertEqual(recorded['recorded'], 'usable')
        ranked = self.invoke('decide', self.request)['results']
        base, = (row for row in ranked if row['key'] == self.base)
        # 独立报价只有 2 张，而不是 3 张报价/2 张收件的联级虚账。
        self.assertEqual(base['matured'], 2)
        self.assertEqual(base['cohort_range']['minimum_cvr'], 0.5)
        self.assertEqual(base['cohort_range']['maximum_cvr'], 0.5)
        self.assertEqual(base['right_censored'], 0)

    def test_second_surface_ranks_independent_quotes_separately(self):
        payload = {'sent': 2, 'received': 1, 'declined': 0, 'awaiting': 1, 'expired': 0,
                   'groups': [['guest-a'], ['guest-b']], 'statuses': ['received', 'pending']}
        self.feed_schema3(self.base, payload)
        row = self.invoke('decide', self.request)['results'][0]
        # 两张独立报价：已收件 1 张、待回执 1 张，比例区间 1/2..1。
        self.assertEqual(row['matured'], 1)
        self.assertEqual(row['right_censored'], 1)
        self.assertEqual(row['cohort_range'],
                         {'settled': 1, 'minimum_cvr': 0.5, 'maximum_cvr': 1.0})

    def test_bad_grouping_is_quarantined_not_ranked(self):
        payload = {'sent': 2, 'received': 1, 'declined': 1, 'awaiting': 0, 'expired': 0,
                   'groups': [['a', 'b'], ['b']], 'statuses': ['received', 'declined']}
        recorded = self.feed_schema3(self.base, payload)
        self.assertEqual(recorded['recorded'], 'quarantined')
        self.assertEqual(self.invoke('decide', self.request)['results'], [])
        diagnose = self.invoke('diagnose-current-inputs', self.request)
        self.assertGreaterEqual(diagnose['violations'], 1)
        self.assertIn('receiving_register_stale', diagnose['findings'][0]['causes'])

    def test_movement_deposit_and_slot_rules_still_govern_ranking(self):
        payload = {'sent': 2, 'received': 2, 'declined': 0, 'awaiting': 0, 'expired': 0,
                   'groups': [['a'], ['b']], 'statuses': ['received', 'received']}
        self.feed_schema3(self.base, payload)
        decide = lambda number, **overrides: self.invoke(
            'decide', {**self.request, 'receipt': f'rule-{number}', **overrides})
        # 机芯不符：无资格。
        self.assertEqual(decide(1, movement='tourbillon')['results'], [])
        # 押金不够：无资格。
        self.assertEqual(decide(2, max_deposit=1)['results'], [])
        # 可接件数超过该入口的 slots：无资格。
        self.assertEqual(decide(3, quantity=4)['results'], [])
        self.assertTrue(decide(4)['results'])
        self.assertEqual(strategy.ACTIONS['decide'], 'rank-watch-intake-offers')


if __name__ == '__main__':
    unittest.main()
