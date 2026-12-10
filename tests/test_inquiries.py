import unittest

from service.domain import inquiries as iq


def sample_problem(**overrides):
    data = {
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
    }
    data.update(overrides)
    return data


class FractionTests(unittest.TestCase):
    def test_arithmetics_stay_exact(self):
        self.assertEqual(iq.Fraction(1, 3) + iq.Fraction(1, 6), iq.Fraction(1, 2))
        self.assertEqual(iq.Fraction(2, 5) * iq.Fraction(3, 4), iq.Fraction(3, 10))
        self.assertTrue(iq.Fraction(1, 3) < iq.Fraction(2, 5))
        self.assertEqual(iq.Fraction(2, 4), iq.Fraction(1, 2))
        self.assertEqual(hash(iq.Fraction(2, 4)), hash(iq.Fraction(1, 2)))

    def test_bad_fractions_are_rejected(self):
        with self.assertRaises(ValueError):
            iq.Fraction(-1)
        with self.assertRaises(ValueError):
            iq.Fraction(1, 0)


class ProblemValidationTests(unittest.TestCase):
    def test_groups_must_partition_every_counterfoil(self):
        data = sample_problem()
        data['scenarios'][0]['groups'] = [['a']]
        with self.assertRaises(ValueError):
            iq.build_problem(data)

    def test_answers_must_partition_every_scenario(self):
        data = sample_problem()
        data['questions'][0]['answers'][1]['scenarios'] = ['indep_recv']
        with self.assertRaises(ValueError):
            iq.build_problem(data)

    def test_unknown_counterfoil_reference_is_rejected(self):
        data = sample_problem()
        data['questions'][0]['copies'] = ['a', 'c']
        with self.assertRaises(ValueError):
            iq.build_problem(data)

    def test_each_scenario_needs_at_least_one_quote(self):
        data = sample_problem()
        data['scenarios'][0]['groups'] = []
        with self.assertRaises(ValueError):
            iq.build_problem(data)

    def test_questions_that_cannot_split_any_state_are_rejected(self):
        data = sample_problem()
        data['questions'] = [data['questions'][0]]
        data['questions'][0]['answers'] = [{'answer': 'all',
                                            'scenarios': ['dup', 'indep_recv', 'indep_split']}]
        problem = iq.build_problem(data)
        with self.assertRaises(ValueError):
            iq.solve(problem)


class SolverTests(unittest.TestCase):
    def setUp(self):
        self.problem = iq.build_problem(sample_problem())
        self.plans, self.all_ids, self.weight = iq.solve(self.problem)

    def test_endpoints_span_pending_quote_outcomes(self):
        low, high = iq.endpoints_of(self.problem, self.all_ids)
        # dup 与 indep_recv 都是全收件，indep_split 是 1/2。
        self.assertEqual(low, iq.Fraction(1, 2))
        self.assertEqual(high, iq.Fraction(1, 1))

    def test_pareto_frontier_for_the_worked_example(self):
        root = self.plans[tuple(sorted(self.all_ids))]
        frontier = {(option['question'], option['worst'], option['average'])
                    for option in root['options']}
        self.assertIn(('roll', 3, iq.Fraction(3)), frontier)
        self.assertIn(('seal', 4, iq.Fraction(8, 5)), frontier)
        # 被支配的问法不应留在前沿上。
        self.assertEqual(len(root['options']), 2)

    def test_continuation_branch_costs_are_weighted(self):
        root = self.plans[tuple(sorted(self.all_ids))]
        seal = next(option for option in root['options'] if option['question'] == 'seal')
        # 1 元骑缝章后，dup 已结，另两批各需 3 元调卷：1 + (2/10)*3 = 8/5。
        self.assertEqual(seal['average'], iq.Fraction(8, 5))
        self.assertEqual(seal['worst'], 4)
        different = next(branch for branch in seal['branches'] if branch['answer'] == 'different')
        self.assertEqual(different['worst'], 4)
        self.assertEqual(different['average'], iq.Fraction(4).to_json())
    def test_min_resolvable_caps(self):
        worst, average = iq.min_resolvable_caps(self.plans, self.all_ids)
        # 最低最贵费用取 roll=3，最低平均费用取 seal=8/5，两者来自不同的帕累托问法。
        self.assertEqual(worst, 3)
        self.assertEqual(average, iq.Fraction(8, 5))

    def test_cost_table_marks_unaffordable_caps(self):
        table = iq.cost_table(self.plans, self.all_ids, 4)
        self.assertEqual([row['resolvable'] for row in table],
                         [False, False, False, True, True])
        self.assertEqual(table[3]['average'], iq.Fraction(3).to_json())
        self.assertEqual(table[3]['question'], 'roll')

    def test_resolved_leaf_costs_nothing(self):
        # 调全卷一次就能锁定单一情形，叶子状态上下限相同、无需再问。
        root = self.plans[tuple(sorted(self.all_ids))]
        roll = next(option for option in root['options'] if option['question'] == 'roll')
        leaf_state = next(branch['state'] for branch in roll['branches'] if branch['answer'] == 'd')
        entry = self.plans[leaf_state]
        self.assertTrue(entry['resolved'])
        self.assertEqual((entry['worst'], entry['average']), (0, iq.Fraction(0)))

    def test_independent_quotes_count_separately_even_when_amounts_match(self):
        # 两联互不相识且各自已收件：两张独立报价，比例 2/2，而不是 1 张。
        problem = iq.build_problem({
            'copies': ['a', 'b'],
            'scenarios': [{'scenario': 'two', 'weight': 1, 'groups': [['a'], ['b']],
                           'statuses': ['received', 'received']}],
            'questions': [{'question': 'roll', 'fee': 1, 'copies': ['a'],
                           'answers': [{'answer': 'x', 'scenarios': ['two']}]}],
        })
        low, high = iq.endpoints_of(problem, {'two'})
        self.assertEqual((low, high), (iq.Fraction(1), iq.Fraction(1)))

    def test_resolved_problem_costs_nothing_at_every_cap(self):
        problem = iq.build_problem({
            'copies': ['a'],
            'scenarios': [{'scenario': 's1', 'weight': 3, 'groups': [['a']],
                           'statuses': ['received']}],
            'questions': [{'question': 'q', 'fee': 1, 'copies': ['a'],
                           'answers': [{'answer': 'x', 'scenarios': ['s1']}]}]})
        plans, all_ids, _ = iq.solve(problem)
        root = plans[tuple(sorted(all_ids))]
        self.assertTrue(root['resolved'])
        table = iq.cost_table(plans, all_ids, 2)
        self.assertTrue(all(row['resolvable'] and row['worst'] == 0 for row in table))
        picked = iq.select_negotiated(plans, all_ids, 0, 0)
        self.assertTrue(picked['feasible'])
        self.assertIsNone(picked['question'])

    def test_matching_endpoints_across_scenarios_need_no_question(self):
        problem = iq.build_problem({
            'copies': ['a'],
            'scenarios': [
                {'scenario': 's1', 'weight': 1, 'groups': [['a']], 'statuses': ['received']},
                {'scenario': 's2', 'weight': 1, 'groups': [['a']], 'statuses': ['received']}],
            'questions': [{'question': 'q', 'fee': 1, 'copies': ['a'], 'answers': [
                {'answer': 'x', 'scenarios': ['s1']}, {'answer': 'y', 'scenarios': ['s2']}]}]})
        plans, all_ids, _ = iq.solve(problem)
        root = plans[tuple(sorted(all_ids))]
        self.assertTrue(root['resolved'])
        self.assertEqual(root['average'], iq.Fraction(0))

    def test_pending_only_scenario_cannot_be_resolved_by_questions(self):
        # 单张待回执报价的内部区间 0..1 无法靠询问情形消除，开单应明确拒绝。
        problem = iq.build_problem({
            'copies': ['a'],
            'scenarios': [{'scenario': 's1', 'weight': 3, 'groups': [['a']],
                           'statuses': ['pending']}],
            'questions': [{'question': 'q', 'fee': 1, 'copies': ['a'],
                           'answers': [{'answer': 'x', 'scenarios': ['s1']}]}]})
        with self.assertRaises(ValueError):
            iq.solve(problem)


class NegotiationTests(unittest.TestCase):
    def setUp(self):
        self.problem = iq.build_problem(sample_problem())
        self.plans, self.all_ids, _ = iq.solve(self.problem)

    def test_both_limits_hold_with_zero_overage(self):
        # 调全卷最贵 3 元、平均 3 元；老板担 4 元、会计给平均 4 元时两边都守得住。
        picked = iq.select_negotiated(self.plans, self.all_ids, 4, 4)
        self.assertTrue(picked['feasible'])
        self.assertEqual(picked['boss_overage'], 0)
        self.assertEqual(picked['accountant_overage'], iq.Fraction(0))

    def test_tight_accountant_prefers_the_cheaper_average_policy(self):
        picked = iq.select_negotiated(self.plans, self.all_ids, 4, 2)
        # seal 平均 8/5 <= 2 且最贵 4 <= 4，无需超支。
        self.assertTrue(picked['feasible'])
        self.assertEqual(picked['question'], 'seal')

    def test_infeasible_limits_report_cheapest_overage_pair(self):
        # 老板担 2 元：roll 超老板 1、超会计 1，总超支 2；seal 超老板 2、不超会计，
        # 总超支同样 2。按老板超支优先选 roll（1 < 2）。
        picked = iq.select_negotiated(self.plans, self.all_ids, 2, 2)
        self.assertFalse(picked['feasible'])
        self.assertEqual(picked['question'], 'roll')
        self.assertEqual(picked['boss_overage'], 1)
        self.assertEqual(picked['accountant_overage'], iq.Fraction(1))
        self.assertEqual(picked['total_overage'], iq.Fraction(2))

    def test_accountant_overage_breaks_ties_when_boss_overage_matches(self):
        # 老板 2 元、会计 1 元：roll=(超老板1, 超会计2)，seal=(超老板2, 超会计3/5)，
        # 总超支 seal=2.6 < roll=3，选 seal。
        picked = iq.select_negotiated(self.plans, self.all_ids, 2, 1)
        self.assertEqual(picked['question'], 'seal')
        self.assertEqual(picked['boss_overage'], 2)
        self.assertEqual(picked['accountant_overage'], iq.Fraction(3, 5))

    def test_dominated_alternative_can_never_be_selected(self):
        picked = iq.select_negotiated(self.plans, self.all_ids, 5, 5)
        self.assertTrue(picked['feasible'])
        # 零超支时按 (最贵, 平均) 取最省：roll=(3,3) 优于 seal=(4,8/5) 的最贵费用。
        self.assertEqual(picked['question'], 'roll')


if __name__ == '__main__':
    unittest.main()
