import unittest

from service.domain import strategy


class DistinctQuoteTests(unittest.TestCase):
    def fold(self, payload):
        return strategy.observation(3, payload)

    def test_counterfoil_copies_count_as_one_quote(self):
        # 原联与收件联抄件同属一张报价：三张联折叠成两张独立报价。
        folded = self.fold({
            'sent': 3, 'received': 2, 'declined': 1, 'awaiting': 0, 'expired': 0,
            'groups': [['original', 'receipt-copy'], ['other']],
            'statuses': ['received', 'declined'],
        })
        self.assertEqual(folded, {'sent': 2, 'received': 1, 'declined': 1,
                                  'awaiting': 0, 'unanswered': 0})

    def test_independent_quotes_remain_separate_with_equal_amounts(self):
        folded = self.fold({
            'sent': 2, 'received': 2, 'declined': 0, 'awaiting': 0, 'expired': 0,
            'groups': [['a'], ['b']], 'statuses': ['received', 'received'],
        })
        self.assertEqual(folded['sent'], 2)
        self.assertEqual(folded['received'], 2)

    def test_pending_quotes_feed_the_ratio_bounds(self):
        folded = self.fold({
            'sent': 3, 'received': 1, 'declined': 0, 'awaiting': 2, 'expired': 0,
            'groups': [['g1'], ['g2'], ['g3', 'g3-copy']],
            'statuses': ['received', 'pending', 'pending'],
        })
        self.assertEqual(folded, {'sent': 3, 'received': 1, 'declined': 0,
                                  'awaiting': 2, 'unanswered': 0})
        bounds = strategy.maturity(folded)
        self.assertEqual(bounds['minimum_cvr'], round(1 / 3, 5))
        self.assertEqual(bounds['maximum_cvr'], 1.0)
        self.assertEqual(bounds['settled'], 1)

    def test_overlapping_groups_are_rejected(self):
        with self.assertRaises(ValueError):
            self.fold({'sent': 2, 'received': 1, 'declined': 0, 'awaiting': 1, 'expired': 0,
                       'groups': [['a', 'b'], ['b']], 'statuses': ['received', 'pending']})

    def test_status_count_mismatch_is_rejected(self):
        with self.assertRaises(ValueError):
            self.fold({'sent': 2, 'received': 1, 'declined': 1, 'awaiting': 0, 'expired': 0,
                       'groups': [['a'], ['b']], 'statuses': ['received']})

    def test_schema3_without_groups_keeps_legacy_counterfoil_counts(self):
        payload = {'sent': 4, 'received': 2, 'declined': 1, 'awaiting': 1, 'expired': 0}
        self.assertEqual(strategy.observation(3, payload),
                         {'sent': 4, 'received': 2, 'declined': 1,
                          'awaiting': 1, 'unanswered': 0})

    def test_legacy_schemas_ignore_group_payloads(self):
        payload = {'sent': 3, 'received': 2, 'declined': 1}
        self.assertEqual(strategy.observation(1, payload)['sent'], 3)
        payload2 = {'sent': 3, 'received': 1, 'declined': 1, 'awaiting': 1, 'expired': 0,
                    'groups': [['a', 'b'], ['c']], 'statuses': ['received', 'declined']}
        self.assertEqual(strategy.observation(2, payload2)['sent'], 3)


class DistinctQuoteRankingTests(unittest.TestCase):
    def base_candidate(self, key, deposit=20, slots=3):
        return {'key': key, 'label': key, 'skills': ['manual'], 'shop': 'barrel-lane',
                'deposit': deposit, 'slots': slots}

    def frame(self, payload):
        return {'state': 'fresh', 'values': strategy.observation(3, payload),
                'schema': 3}

    def test_ranking_uses_distinct_quote_denominator(self):
        entries = {'dup-shop': self.base_candidate('dup-shop'),
                   'indep-shop': self.base_candidate('indep-shop')}
        # 问题场景：报出 3 联实为 2 张报价，1 张收件、1 张谢绝。
        dup_frame = self.frame({
            'sent': 3, 'received': 2, 'declined': 1, 'awaiting': 0, 'expired': 0,
            'groups': [['orig', 'copy'], ['other']], 'statuses': ['received', 'declined']})
        # 独立两张报价，金额相同也各算一张：1 张收件、1 张谢绝，口径相同但联数不重复。
        indep_frame = self.frame({
            'sent': 2, 'received': 1, 'declined': 1, 'awaiting': 0, 'expired': 0,
            'groups': [['a'], ['b']], 'statuses': ['received', 'declined']})
        active = {'entries': entries, 'ttl': 90}
        ask = {'watch': 'manual', 'budget': 600, 'needed': 1, 'segment': 'old-quarter'}
        ranked = strategy.select(active, ask,
                                 {'dup-shop': dup_frame, 'indep-shop': indep_frame}, {}, 0)
        self.assertEqual([row['key'] for row in ranked], ['dup-shop', 'indep-shop'])
        # 折叠后两店成熟样本都是 2 张独立报价，排序键相同，按 key 定序。
        self.assertEqual(ranked[0]['matured'], 2)
        self.assertEqual(ranked[0]['cohort_range']['minimum_cvr'], 0.5)
        self.assertEqual(ranked[1]['matured'], 2)

    def test_duplicate_counterfoils_no_longer_inflate_the_denominator(self):
        entries = {'shop': self.base_candidate('shop')}
        inflated = self.frame({
            'sent': 3, 'received': 2, 'declined': 1, 'awaiting': 0, 'expired': 0,
            'groups': [['orig', 'copy'], ['other']], 'statuses': ['received', 'declined']})
        active = {'entries': entries, 'ttl': 90}
        ask = {'watch': 'manual', 'budget': 600, 'needed': 1, 'segment': 'old-quarter'}
        ranked = strategy.select(active, ask, {'shop': inflated}, {}, 0)
        self.assertEqual(ranked[0]['matured'], 2)
        self.assertEqual(ranked[0]['right_censored'], 0)


if __name__ == '__main__':
    unittest.main()
