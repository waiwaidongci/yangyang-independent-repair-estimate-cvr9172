import time
import unittest

from tests.test_operator import OperatorSetup


class RankingPerformanceTests(OperatorSetup, unittest.TestCase):
    def setUp(self):
        self.start()
        self.prepare()
        self.feed()
        # 预热，避免首次建连和编译干扰计时。
        self.invoke('decide', {**self.request, 'receipt': 'warmup-receipt'})

    def test_nineteenth_fastest_of_twenty_rankings_is_under_100ms(self):
        durations = []
        for number in range(20):
            request = {**self.request, 'receipt': f'perf-receipt-{number}'}
            started = time.perf_counter()
            self.invoke('decide', request)
            durations.append((time.perf_counter() - started) * 1000)
        durations.sort()
        self.assertLessEqual(durations[18], 100.0)

    def test_two_booking_surfaces_share_the_same_ranking_contract(self):
        first = self.invoke('decide', {**self.request, 'receipt': 'surface-1'})
        second = self.invoke('decide', {**self.request, 'scope': 'bridge-watch-counter',
                                        'receipt': 'bridge-1'})
        # 第二个入口没有观测帧，按规则无合格候选，而不是抛出异常或退回联级口径。
        self.assertIsNotNone(first['selected'])
        self.assertIsNone(second['selected'])
        self.assertEqual(second['results'], [])


if __name__ == '__main__':
    unittest.main()
