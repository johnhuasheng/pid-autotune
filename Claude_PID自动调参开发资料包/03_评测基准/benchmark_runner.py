"""Synthetic PID benchmark harness, not an automatic tuner or hardware driver.

Python standard library only. Models and units are intentionally simplified.
"""
import argparse
import csv
import json
import math
import random
from collections import deque
from pathlib import Path


def clamp(value, low, high):
    return min(high, max(low, value))


class PID:
    """Parallel continuous-gain PID discretized at fixed dt.

    u = bias + direction*(kp*e + ki*integral(e*dt) - kd*filtered(dy/dt)).
    Derivative acts on measurement; conditional integration limits windup.
    """

    def __init__(self, gains, dt, limits, direction=1, derivative_tau=0.02, bias=0):
        self.kp, self.ki, self.kd = (float(x) for x in gains)
        self.dt = float(dt)
        self.low, self.high = limits
        self.direction = direction
        self.derivative_tau = derivative_tau
        self.bias = bias
        self.integral = 0.0
        self.previous_y = None
        self.derivative = 0.0

    def update(self, target, measured):
        error = target - measured
        raw_d = 0 if self.previous_y is None else (measured - self.previous_y) / self.dt
        alpha = self.dt / (self.derivative_tau + self.dt)
        self.derivative += alpha * (raw_d - self.derivative)
        candidate_i = self.integral + error * self.dt
        candidate_u = self.bias + self.direction * (
            self.kp * error + self.ki * candidate_i - self.kd * self.derivative
        )
        delta_u_i = self.direction * self.ki * (candidate_i - self.integral)
        driving_further_into_saturation = (
            candidate_u > self.high and delta_u_i > 0
        ) or (candidate_u < self.low and delta_u_i < 0)
        if not driving_further_into_saturation:
            self.integral = candidate_i
        raw_u = self.bias + self.direction * (
            self.kp * error + self.ki * self.integral - self.kd * self.derivative
        )
        self.previous_y = measured
        return clamp(raw_u, self.low, self.high), raw_u


def rk4_step(state, dt, derivative):
    def plus(a, b, factor):
        return tuple(x + factor * y for x, y in zip(a, b))
    a = derivative(state)
    b = derivative(plus(state, a, dt / 2))
    c = derivative(plus(state, b, dt / 2))
    d = derivative(plus(state, c, dt))
    return tuple(x + dt * (v + 2*w + 2*z + q) / 6
                 for x, v, w, z, q in zip(state, a, b, c, d))


def plant_step(kind, state, u, dt, p, disturbance=0):
    gain = p.get('gain', 1)
    deadband = p.get('deadband', 0)
    effective_u = math.copysign(max(abs(u) - deadband, 0), u)
    if kind == 'first_order':
        derivative = lambda s: ((-s[0] + gain*effective_u + disturbance) / p['tau'],)
    elif kind == 'second_order':
        wn, zeta = p['wn'], p['zeta']
        derivative = lambda s: (s[1], wn**2*(gain*effective_u - s[0]) - 2*zeta*wn*s[1] + disturbance)
    elif kind == 'position':
        derivative = lambda s: (s[1], (gain*effective_u - p['damping']*s[1] + disturbance) / p['mass'])
    elif kind == 'tank':
        derivative = lambda s: ((gain*max(effective_u, 0) - p['outlet']*math.sqrt(max(s[0], 0)) + disturbance) / p['area'],)
    else:
        raise ValueError('Unsupported benchmark plant: ' + kind)
    result = rk4_step(state, dt, derivative)
    return (max(result[0], 0),) if kind == 'tank' else result


def metrics(trace, case):
    dt, step_time = case['dt'], case['step_time']
    active = [r for r in trace if r['timestamp_s'] >= step_time]
    if not active:
        return {'valid': False, 'reason': 'No samples after target step'}
    amplitude = abs(case['target'] - case['initial_y'])
    scale = max(amplitude, 1e-9)
    errors = [r['setpoint'] - r['plant_y_true'] for r in active]
    signed = 1 if case['target'] >= case['initial_y'] else -1
    overshoot = max(0, max(signed*(r['plant_y_true'] - case['target']) for r in active)) / scale
    band = max(case.get('settling_band_abs', 0), case.get('settling_band_fraction', 0.02)*scale)
    bad_indices = [i for i, e in enumerate(errors) if abs(e) > band]
    settling = None
    candidate_index = 0 if not bad_indices else bad_indices[-1] + 1
    if candidate_index < len(active):
        tail_duration = active[-1]['timestamp_s'] - active[candidate_index]['timestamp_s']
        if tail_duration >= case.get('minimum_hold_s', 0.5):
            settling = active[candidate_index]['timestamp_s'] - step_time
    tail_count = max(1, len(errors)//10)
    window_duration = len(active)*dt
    return {
        'valid': True,
        'iae': sum(abs(e) for e in errors)*dt,
        'normalized_mean_abs_error': sum(abs(e) for e in errors)/len(errors)/scale,
        'rmse': math.sqrt(sum(e*e for e in errors)/len(errors)),
        'overshoot_fraction': overshoot,
        'tail_mean_error': sum(errors[-tail_count:])/tail_count,
        'tail_mean_abs_error': sum(abs(e) for e in errors[-tail_count:])/tail_count,
        'settling_time_s': settling,
        'settling_band_abs': band,
        'observed_window_s': window_duration,
        'settling_is_finite_observation_only': True,
        'saturation_fraction': sum(r['saturated'] for r in active)/len(active),
        'output_total_variation': sum(abs(b['output_u']-a['output_u']) for a,b in zip(active,active[1:])),
        'evaluation_signal': 'plant_y_true (simulation-only ground truth)',
    }


def simulate(case, gains=None, seed=0):
    dt, p = case['dt'], case['plant']
    kind = p['kind']
    state = (case['initial_y'], 0) if kind in ('second_order', 'position') else (case['initial_y'],)
    delay_n = round(p.get('delay_s', 0)/dt)
    if abs(delay_n*dt-p.get('delay_s', 0)) > 1e-8:
        raise ValueError('This harness requires delay to be an integer multiple of dt')
    delay = deque([case.get('u_initial', 0)]*delay_n)
    controller = PID(gains or case['baseline_gains'], dt, case['output_limits'],
                     case.get('direction', 1), case.get('derivative_filter_tau_s', 0.02), case.get('bias', 0))
    rng = random.Random(seed)
    trace, status, reason = [], 'completed', None
    for i in range(round(case['duration_s']/dt)):
        t = round(i*dt, 10)
        y = state[0]
        target = case['initial_y'] if t < case['step_time'] else case['target']
        measured = y + rng.gauss(0, case.get('measurement_noise_std', 0))
        if not math.isfinite(measured) or not case['state_limits'][0] <= y <= case['state_limits'][1]:
            status, reason = 'aborted', 'state_limit_or_nonfinite_measurement'
            break
        u, raw_u = controller.update(target, measured)
        if not math.isfinite(u) or not math.isfinite(raw_u):
            status, reason = 'aborted', 'nonfinite_controller_output'
            break
        trace.append({'timestamp_s': t, 'setpoint': target, 'measurement_y': measured,
                      'plant_y_true': y, 'output_u': u, 'raw_output_u': raw_u,
                      'saturated': int(abs(raw_u-u)>1e-12)})
        applied = u
        if delay_n:
            delay.append(u)
            applied = delay.popleft()
        d = case.get('disturbance', {})
        disturbance = d.get('value', 0) if t >= d.get('at_s', float('inf')) else 0
        next_state = plant_step(kind, state, applied, dt, p, disturbance)
        if any(not math.isfinite(x) for x in next_state) or not case['state_limits'][0] <= next_state[0] <= case['state_limits'][1]:
            status, reason = 'aborted', 'predicted_state_limit_or_nonfinite_state'
            break
        state = next_state
    return {'case_id': case['id'], 'status': status, 'stop_reason': reason,
            'gains': list(gains or case['baseline_gains']), 'seed': seed,
            'metrics': metrics(trace, case),
            'reference_only': True, 'is_autotuning_result': False}, trace


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cases', type=Path, default=Path(__file__).with_name('cases.json'))
    parser.add_argument('--case', default='all')
    parser.add_argument('--gains', help='kp,ki,kd; nonnegative magnitudes, direction comes from case')
    parser.add_argument('--seed', type=int, default=0)
    parser.add_argument('--output', type=Path, default=Path('benchmark_output'))
    args = parser.parse_args()
    cases = json.loads(args.cases.read_text(encoding='utf-8'))['cases']
    selected = cases if args.case == 'all' else [c for c in cases if c['id'] == args.case]
    if not selected:
        parser.error('Unknown case: ' + args.case)
    gains = None if not args.gains else [float(x) for x in args.gains.split(',')]
    if gains is not None and (len(gains) != 3 or any(not math.isfinite(x) or x < 0 for x in gains)):
        parser.error('gains must be three finite nonnegative values')
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    for case in selected:
        result, trace = simulate(case, gains, args.seed)
        results.append(result)
        with (args.output/(case['id']+'.csv')).open('w', newline='', encoding='utf-8-sig') as stream:
            fields = ['timestamp_s','setpoint','measurement_y','plant_y_true','output_u','raw_output_u','saturated']
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            writer.writerows(trace)
    (args.output/'summary.json').write_text(json.dumps({
        'data_origin':'synthetic simplified models; no real equipment measured',
        'purpose':'reference candidates and evaluation harness; not an automatic PID tuner',
        'results':results},ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({'cases':len(results),'completed':sum(r['status']=='completed' for r in results),
                      'aborted':sum(r['status']=='aborted' for r in results),'output':str(args.output.resolve()),
                      'automatic_tuning_performed':False},ensure_ascii=False,indent=2))


if __name__ == '__main__':
    main()
