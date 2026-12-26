import copy
import json
import math
import unittest
from pathlib import Path
from benchmark_runner import PID, plant_step, simulate

CASES = json.loads(Path(__file__).with_name('cases.json').read_text(encoding='utf-8'))['cases']


class BenchmarkChecks(unittest.TestCase):
    def test_first_order_against_analytic_solution(self):
        state=(0.0,)
        for _ in range(100):
            state=plant_step('first_order',state,1,0.01,{'gain':1,'tau':1})
        self.assertAlmostEqual(state[0],1-math.exp(-1),places=8)

    def test_derivative_has_no_setpoint_kick(self):
        pid=PID([0,0,2],0.01,[-100,100])
        pid.update(0,0)
        self.assertEqual(pid.update(1,0)[0],0)

    def test_conditional_integration_does_not_wind_up(self):
        pid=PID([10,2,0],0.01,[-1,1])
        for _ in range(1000):pid.update(100,0)
        self.assertEqual(pid.integral,0)

    def test_reverse_acting_plant_reaches_reference(self):
        case=next(c for c in CASES if c['id']=='R01')
        result,trace=simulate(case)
        self.assertEqual(result['status'],'completed')
        self.assertLess(abs(trace[-1]['plant_y_true']-case['target']),0.03)

    def test_zero_controller_is_not_reported_as_settled(self):
        result,_=simulate(CASES[0],[0,0,0])
        self.assertIsNone(result['metrics']['settling_time_s'])
        self.assertGreater(result['metrics']['normalized_mean_abs_error'],0.9)

    def test_saturated_output_never_exceeds_limits(self):
        case=next(c for c in CASES if c['id']=='V01')
        result,trace=simulate(case,[50,30,0])
        self.assertTrue(all(case['output_limits'][0]<=r['output_u']<=case['output_limits'][1] for r in trace))
        self.assertGreater(result['metrics']['tail_mean_abs_error'],0.5)

    def test_state_limit_aborts_experiment(self):
        case=copy.deepcopy(next(c for c in CASES if c['id']=='M01'))
        case['state_limits']=[-0.05,0.05]
        result,_=simulate(case)
        self.assertEqual(result['status'],'aborted')
        self.assertIn('state_limit',result['stop_reason'])

    def test_noise_seed_reproduces_trace(self):
        case=next(c for c in CASES if c['id']=='F01')
        self.assertEqual(simulate(case,seed=17),simulate(case,seed=17))
        self.assertNotEqual(simulate(case,seed=17)[1],simulate(case,seed=18)[1])

    def test_baseline_candidates_remain_finite(self):
        for case in CASES:
            with self.subTest(case=case['id']):
                result,trace=simulate(case)
                self.assertEqual(result['status'],'completed')
                self.assertTrue(all(math.isfinite(r['plant_y_true']) for r in trace))


if __name__ == '__main__':
    unittest.main(verbosity=2)
