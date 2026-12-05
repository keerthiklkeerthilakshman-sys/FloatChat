"""Exploratory, source-local anomaly screening; never edits data or QC flags."""
import math
import sqlite3
import time
from collections import defaultdict
from typing import Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .database import QueryError

VARIABLES = {
    'temperature_c': ('temperature', '°C', 0.05, 'temperature_mode'),
    'salinity_psu': ('salinity', 'PSU', 0.01, 'salinity_mode'),
}
ANOMALY_EXAMPLES = ['Find temperature anomalies', 'Find salinity anomalies',
                    'Find temperature spikes', 'Find salinity spikes']
MIN_SUPPORT = 8
PRESSURE_BIN = 50
MAX_NEIGHBOR_DISTANCE = 100
ROBUST_SCALE = 1.4826


class AnomalyOptions(BaseModel):
    model_config = ConfigDict(extra='forbid')
    variable: Literal['temperature_c', 'salinity_psu'] = 'temperature_c'
    method: Literal['peers', 'spikes'] = 'peers'
    threshold: float = Field(default=3.5, ge=2, le=8, allow_inf_nan=False)
    float_id: str | None = Field(default=None, min_length=1, max_length=32, pattern=r'^[a-zA-Z0-9_-]+$')
    min_pressure: float = Field(default=0, ge=0, le=12000, allow_inf_nan=False)
    max_pressure: float = Field(default=12000, ge=0, le=12000, allow_inf_nan=False)

    @model_validator(mode='after')
    def valid_pressure_range(self):
        if self.min_pressure > self.max_pressure:
            raise ValueError('Minimum pressure must not exceed maximum pressure.')
        return self


def exact_anomaly_options(question):
    # Exact commands only: never silently drop a user's extra region/date filters.
    normalized = question.lower().strip().rstrip('.?!')
    for example in ANOMALY_EXAMPLES:
        if normalized == example.lower():
            return AnomalyOptions(variable='salinity_psu' if 'salinity' in normalized else 'temperature_c',
                                  method='spikes' if 'spikes' in normalized else 'peers')
    return None


def select_data(conn, options, max_records, deadline):
    """Trusted, parameterized SQL on the already selected connection. No LLM SQL."""
    variable = options.variable  # Pydantic enum, never arbitrary column text.
    mode = VARIABLES[variable][3]
    predicates = [f'{variable} IS NOT NULL', 'pressure_dbar BETWEEN ? AND ?']
    parameters = [options.min_pressure, options.max_pressure]
    if options.float_id:
        predicates.append('float_id = ?')
        parameters.append(options.float_id)
    where = ' AND '.join(predicates)
    if options.method == 'peers':
        sql = f'''SELECT profile_id, float_id, profile_time, latitude, longitude, source_file,
{mode} AS data_mode, CAST(pressure_dbar / {PRESSURE_BIN} AS INTEGER) * {PRESSURE_BIN} AS pressure_dbar,
AVG({variable}) AS value, COUNT(*) AS observations_in_bin
FROM observations WHERE {where}
GROUP BY profile_id, float_id, profile_time, latitude, longitude, source_file, {mode},
CAST(pressure_dbar / {PRESSURE_BIN} AS INTEGER)
ORDER BY profile_id, pressure_dbar'''
    else:
        sql = f'''SELECT profile_id, float_id, profile_time, latitude, longitude, source_file,
{mode} AS data_mode, pressure_dbar, {variable} AS value, level_index
FROM observations WHERE {where}
ORDER BY profile_id, pressure_dbar, level_index'''
    conn.set_progress_handler(lambda: int(time.monotonic() > deadline), 1000)
    try:
        cursor = conn.execute(sql, parameters)
        columns = [d[0] for d in cursor.description]
        values = cursor.fetchmany(max_records + 1)
    except sqlite3.Error as exc:
        raise QueryError('The anomaly scan could not finish within its query budget. Narrow the float or pressure range.') from exc
    finally:
        conn.set_progress_handler(None, 0)
    if len(values) > max_records:
        raise QueryError(f'This scan exceeds {max_records:,} analysis records. Select a float or narrow the pressure range; no partial result was analysed.')
    return [dict(zip(columns, row)) for row in values], sql, parameters


def robust_baseline(values, floor):
    center = float(np.median(values))
    mad = float(np.median(np.abs(values - center)))
    return center, max(ROBUST_SCALE * mad, floor), ROBUST_SCALE * mad < floor


def score_record(record, expected, scale, support, floor_used, options):
    value = float(record['value'])
    score = (value - expected) / scale
    return {**record, 'expected_value': expected, 'deviation': value - expected,
            'score': score, 'lower_bound': expected - options.threshold * scale,
            'upper_bound': expected + options.threshold * scale,
            'baseline_support': support, 'scale_floor_used': floor_used,
            'flagged': abs(score) > options.threshold}


def peer_records(records, options, deadline):
    groups = defaultdict(list)
    for r in records:
        timestamp = r['profile_time'] or ''
        if (len(timestamp) < 7 or not timestamp[5:7].isdigit()
                or not 1 <= int(timestamp[5:7]) <= 12
                or not r['float_id'] or r['float_id'] == 'unknown'
                or r['latitude'] is None or r['longitude'] is None):
            continue
        # Match float, season, approximate region, pressure and processing mode.
        key = (r['float_id'], timestamp[5:7], math.floor(r['latitude'] / 5),
               math.floor(((r['longitude'] + 180) % 360 - 180) / 5),
               r['pressure_dbar'], r['data_mode'])
        groups[key].append(r)
    for group in groups.values():
        check_deadline(deadline)
        if len({r['profile_id'] for r in group}) < MIN_SUPPORT:
            continue
        center, scale, floored = robust_baseline(np.array([r['value'] for r in group]), VARIABLES[options.variable][2])
        for r in group:
            yield score_record(r, center, scale, len(group), floored, options)


def spike_records(records, options, deadline):
    profiles = defaultdict(list)
    for r in records:
        profiles[(r['profile_id'], r['data_mode'])].append(r)
    for profile in profiles.values():
        check_deadline(deadline)
        # The loader sorts by pressure; remove all duplicate-pressure readings.
        p = np.array([r['pressure_dbar'] for r in profile])
        _, inverse, counts = np.unique(p, return_inverse=True, return_counts=True)
        profile = [r for i, r in enumerate(profile) if counts[inverse[i]] == 1]
        if len(profile) < MIN_SUPPORT + 6:
            continue
        p = np.array([r['pressure_dbar'] for r in profile])
        x = np.array([r['value'] for r in profile])
        pw = np.lib.stride_tricks.sliding_window_view(p, 7)
        xw = np.lib.stride_tricks.sliding_window_view(x, 7)
        valid = ((pw[:, 3] - pw[:, 0]) <= MAX_NEIGHBOR_DISTANCE) & ((pw[:, 6] - pw[:, 3]) <= MAX_NEIGHBOR_DISTANCE)
        if np.count_nonzero(valid) < MIN_SUPPORT:
            continue
        # Nine linear predictions bracket the test value using 3 readings on
        # either side. The test value is excluded. Their median resists one
        # spiked neighbor and respects unequal pressure spacing / linear trends.
        left_p, right_p = pw[:, :3, None], pw[:, None, 4:]
        left_x, right_x = xw[:, :3, None], xw[:, None, 4:]
        predictions = left_x + (right_x - left_x) * (pw[:, 3, None, None] - left_p) / (right_p - left_p)
        expected = np.median(predictions, axis=(1, 2))
        residual = x[3:-3] - expected
        center, scale, floored = robust_baseline(residual[valid], VARIABLES[options.variable][2])
        support = int(np.count_nonzero(valid))
        for index in np.flatnonzero(valid):
            record = score_record(profile[index + 3], float(expected[index] + center), scale, support, floored, options)
            # A curved but monotonic thermocline is not an isolated spike.
            neighbors = (x[index + 2], x[index + 4])
            outside_neighbors = record['value'] < min(neighbors) or record['value'] > max(neighbors)
            record['flagged'] = bool(record['flagged'] and outside_neighbors)
            yield record


def check_deadline(deadline):
    if time.monotonic() > deadline:
        raise QueryError('The anomaly scan exceeded its time budget. Narrow the float or pressure range.')


def detect_anomalies(conn, options, source_label, max_records=500_000, result_limit=200, timeout=20):
    started = time.monotonic()
    deadline = started + timeout
    records, sql, parameters = select_data(conn, options, max_records, deadline)
    records = [r for r in records if math.isfinite(r['value']) and math.isfinite(r['pressure_dbar'])]
    scorer = peer_records if options.method == 'peers' else spike_records
    scored = list(scorer(records, options, deadline))
    check_deadline(deadline)
    flagged = sorted((r for r in scored if r['flagged']), key=lambda r: (-abs(r['score']), r['profile_id'], r['pressure_dbar']))
    displayed = flagged[:result_limit]
    unflagged = [r for r in scored if not r['flagged']]
    # A deterministic, evenly spaced display sample; all eligible records above
    # were scored. These display points are never used to fit the baseline.
    indices = np.linspace(0, len(unflagged) - 1, min(300, len(unflagged)), dtype=int) if unflagged else []
    chart_points = [unflagged[i] for i in indices] + displayed
    name, unit, floor, _ = VARIABLES[options.variable]
    record_kind = 'profile-pressure bins' if options.method == 'peers' else 'measurements'
    if not records:
        answer = f'No valid {name} measurements with pressure values match this selection in {source_label}.'
    elif not scored:
        detail = ('At least eight distinct profiles must share a float, calendar month, 5° region, 50 dbar pressure bin and processing mode. Try the spike check for a single profile.'
                  if options.method == 'peers' else 'A profile needs at least eight testable interior readings, each with three distinct-pressure neighbors on either side within 100 dbar (at least 14 readings in total).')
        answer = f'There is not enough comparable data to assess {name} anomalies in {source_label}. {detail}'
    else:
        answer = (f'Flagged {len(flagged):,} of {len(scored):,} assessed {name} {record_kind} in {source_label} '
                  f'at a score threshold of {options.threshold:g}. '
                  f'{len(records) - len(scored):,} records could not be assessed. '
                  'Flags identify candidates for review; they do not establish sensor failure or an ocean event.')
    if len(flagged) > result_limit:
        answer += f' The table and export contain the {result_limit} highest-scoring candidates.'
    notes = [f'Only {source_label} supplies both measurements and baselines. No reference data is taken from another source.',
             'Only non-null measurements already accepted by the Argo QC policy are screened; rejected readings remain excluded.',
             f'Score = (observed − expected) / max(1.4826 × MAD, {floor:g} {unit}). A candidate requires |score| > {options.threshold:g}.',
             f'The {floor:g} {unit} scale floor is an exploratory application setting, not sensor uncertainty or an official Argo threshold.',
             'Scores are not probabilities or formal significance tests. Natural variability, fronts, drift and baseline contamination can affect the result. No measurements or quality flags are changed.',
             f'Analysis unit: {record_kind}. Chart shows all displayed candidates plus up to 300 evenly sampled unflagged assessed records; it is not a complete data distribution.']
    if options.method == 'peers':
        notes += ['Each profile contributes one mean per 50 dbar bin. Baselines group the same float, calendar month (all years), 5° latitude/longitude cell and variable processing mode; eight distinct profiles are required.',
                  'Expected value is the group median, including the tested profile. These approximate regions and bins do not remove all seasonal or spatial variability. Duplicate profiles imported in different files may bias support.']
    else:
        notes += ['Expected value is the median of nine linear interpolations from three neighbors above and three below, plus the profile median residual. Neighbors must be within 100 dbar of the test reading.',
                  'A spike must also lie outside the values of its two immediate pressure neighbors. This avoids flagging a monotonic thermocline solely because it curves; a large score alone is insufficient for this method.',
                  'Scale uses residuals within the same profile and processing mode. Edges, duplicate pressures, large gaps and profiles with fewer than eight eligible interior readings are not assessed. This is an exploratory spike heuristic, not the official Argo spike test.']
    columns = ['float_id', 'profile_time', 'pressure_dbar', 'value', 'expected_value', 'deviation',
               'score', 'lower_bound', 'upper_bound', 'baseline_support', 'scale_floor_used',
               'latitude', 'longitude', 'source_file', 'profile_id']
    return {'kind': 'result', 'engine': 'anomaly', 'answer': answer, 'source_label': source_label,
            'columns': columns, 'rows': [{c: r[c] for c in columns} for r in displayed],
            'truncated': len(flagged) > result_limit, 'sql': sql, 'sql_parameters': parameters,
            'assumptions': notes, 'warnings': [], 'elapsed_ms': round((time.monotonic() - started) * 1000),
            'chart': {'type': 'anomaly', 'points': chart_points, 'variable': options.variable, 'unit': unit},
            'anomaly': {'options': options.model_dump(), 'record_kind': record_kind, 'loaded': len(records),
                        'assessed': len(scored), 'flagged': len(flagged), 'unassessed': len(records) - len(scored),
                        'status': 'assessed' if scored else 'insufficient_data' if records else 'no_data',
                        'display_limit': result_limit}}
