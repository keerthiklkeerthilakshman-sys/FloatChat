import hashlib
import json
import sqlite3

import httpx
import numpy as np
import pytest
from pydantic import ValidationError

from app.anomalies import AnomalyOptions, detect_anomalies
from app.database import QueryError, initialize
from app.llm import GroqClient, make_plan
from app.schema import COLUMNS
from conftest import session_headers


def add_records(conn, profiles):
    records = []
    for index, profile in enumerate(profiles):
        base = dict(float_id='1234567', profile_time='2024-03-01T00:00:00Z',
                    profile_id=f'profile-{index}', latitude=1., longitude=82.,
                    source_file='test.nc', pressure_dbar=100., temperature_mode='R', salinity_mode='R')
        base.update(profile)
        records.append(tuple(base.get(c) for c in COLUMNS))
    conn.executemany('INSERT INTO observations VALUES (' + ','.join('?' for _ in COLUMNS) + ')', records)
    conn.commit()


@pytest.fixture
def conn():
    connection = sqlite3.connect(':memory:')
    initialize(connection)
    yield connection
    connection.close()


@pytest.mark.parametrize('variable,baseline,outlier', [('temperature_c', 20., 30.), ('salinity_psu', 35., 40.)])
def test_peers_find_known_outlier_and_stable_scale(conn, variable, baseline, outlier):
    add_records(conn, [{variable: baseline} for _ in range(8)] + [{variable: outlier}])
    result = detect_anomalies(conn, AnomalyOptions(variable=variable), 'fixture')
    assert result['anomaly']['assessed'] == 9
    assert result['anomaly']['flagged'] == 1
    assert result['rows'][0]['value'] == outlier
    assert result['rows'][0]['expected_value'] == baseline
    assert result['rows'][0]['baseline_support'] == 9
    assert result['rows'][0]['scale_floor_used'] is True
    json.dumps(result, allow_nan=False)


def test_no_flags_is_different_from_insufficient_data(conn):
    add_records(conn, [{'temperature_c': 20.} for _ in range(8)])
    result = detect_anomalies(conn, AnomalyOptions(), 'fixture')
    assert result['anomaly']['status'] == 'assessed' and result['anomaly']['flagged'] == 0
    assert len(result['chart']['points']) == 8
    conn.execute('DELETE FROM observations WHERE profile_id = ?', ('profile-7',))
    result = detect_anomalies(conn, AnomalyOptions(), 'fixture')
    assert result['anomaly']['status'] == 'insufficient_data'
    assert 'not enough comparable data' in result['answer']


@pytest.mark.parametrize('difference', [
    {'float_id':'7654321'}, {'latitude':20.}, {'longitude':100.},
    {'profile_time':'2024-06-01T00:00:00Z'}, {'pressure_dbar':1000.},
    {'temperature_mode':'D'}, {'latitude':None}, {'profile_time':None}])
def test_peers_never_mix_different_contexts(conn, difference):
    add_records(conn, [{'temperature_c':20.} for _ in range(8)] + [{'temperature_c':50., **difference}])
    result = detect_anomalies(conn, AnomalyOptions(), 'fixture')
    assert result['anomaly']['assessed'] == 8
    assert result['anomaly']['flagged'] == 0
    assert result['anomaly']['unassessed'] == 1


def test_each_profile_contributes_one_mean_not_levels_as_independent_peers(conn):
    add_records(conn, [{'profile_id':'one-profile', 'pressure_dbar':100+i, 'temperature_c':20+i} for i in range(30)])
    result = detect_anomalies(conn, AnomalyOptions(), 'fixture')
    assert result['anomaly']['loaded'] == 1
    assert result['anomaly']['assessed'] == 0


def add_linear_profile(conn, spike=False, gap=False, n=25):
    # Unequal pressure spacing verifies interpolation, not index-based smoothing.
    pressure = np.cumsum(np.arange(n) % 3 + 1.)
    if gap:
        pressure *= 100
    values = 20 - pressure * .01
    if spike:
        values[12] += 8
    add_records(conn, [{'profile_id':'single-profile', 'pressure_dbar':float(p),
                       'temperature_c':float(v), 'level_index':i} for i, (p,v) in enumerate(zip(pressure, values))])


def test_spikes_detect_one_spike_without_flagging_neighboring_gradient(conn):
    add_linear_profile(conn, spike=True)
    result = detect_anomalies(conn, AnomalyOptions(method='spikes'), 'fixture')
    assert result['anomaly']['assessed'] == 19
    assert result['anomaly']['flagged'] == 1
    assert result['rows'][0]['pressure_dbar'] == 25.
    assert result['rows'][0]['deviation'] == pytest.approx(8.)


def test_spikes_accept_linear_profiles_and_skip_large_gaps(conn):
    add_linear_profile(conn)
    result = detect_anomalies(conn, AnomalyOptions(method='spikes'), 'fixture')
    assert result['anomaly']['flagged'] == 0 and result['anomaly']['assessed'] == 19
    conn.execute('DELETE FROM observations')
    add_linear_profile(conn, spike=True, gap=True)
    result = detect_anomalies(conn, AnomalyOptions(method='spikes'), 'fixture')
    assert result['anomaly']['status'] == 'insufficient_data'


def test_missing_values_short_profiles_and_pressure_filters(conn):
    add_linear_profile(conn, n=10)
    result = detect_anomalies(conn, AnomalyOptions(method='spikes'), 'fixture')
    assert result['anomaly']['assessed'] == 0
    result = detect_anomalies(conn, AnomalyOptions(variable='salinity_psu'), 'fixture')
    assert result['anomaly']['status'] == 'no_data'
    result = detect_anomalies(conn, AnomalyOptions(min_pressure=1000), 'fixture')
    assert result['anomaly']['loaded'] == 0


def test_curved_monotonic_thermocline_is_not_an_isolated_spike(conn):
    add_records(conn, [{'profile_id':'thermocline', 'pressure_dbar':i * 3.,
                       'temperature_c':float(30 * np.exp(-i / 5))} for i in range(30)])
    result = detect_anomalies(conn, AnomalyOptions(method='spikes'), 'fixture')
    assert result['anomaly']['assessed'] == 24
    assert result['anomaly']['flagged'] == 0


def test_full_analysis_before_display_limit_and_hard_scan_budget(conn):
    for i in range(5):
        add_records(conn, [{'profile_id':f'p{i}-{j}', 'float_id':str(i), 'temperature_c':20. if j<8 else 30.} for j in range(9)])
    result = detect_anomalies(conn, AnomalyOptions(), 'fixture', result_limit=2)
    assert result['anomaly']['flagged'] == 5 and len(result['rows']) == 2 and result['truncated']
    with pytest.raises(QueryError, match='no partial result'):
        detect_anomalies(conn, AnomalyOptions(), 'fixture', max_records=10)
    with pytest.raises(QueryError, match='budget'):
        detect_anomalies(conn, AnomalyOptions(), 'fixture', timeout=-1)


@pytest.mark.parametrize('options', [
    {'variable':'pressure_dbar'}, {'method':'exec'}, {'threshold':float('nan')},
    {'threshold':0}, {'min_pressure':200, 'max_pressure':100}, {'month':'March'},
    {'float_id':"'; DROP TABLE observations; --"}])
def test_options_validation(options):
    with pytest.raises(ValidationError):
        AnomalyOptions(**options)


def test_exact_anomaly_chat_without_key_and_no_discarded_filters():
    client = GroqClient('', 'test')
    plan = make_plan(client, 'Find salinity spikes', {}, [])
    assert plan.anomaly.variable == 'salinity_psu' and plan.anomaly.method == 'spikes'
    plan = make_plan(client, 'Find salinity spikes in March near the equator', {}, [])
    assert plan.anomaly is None and plan.clarification


def test_api_upload_isolation_removal_and_no_permanent_writes(app_client, make_nc):
    app, client = app_client
    first, second = session_headers(client), session_headers(client)
    before = hashlib.sha256(app.state.settings.database.read_bytes()).digest()
    values = [20-i*.05 for i in range(25)]
    values[12] += 8
    def upload(h, values):
        content = make_nc(temperatures=values, adjusted=values, temp_qc='1'*25,
                          adjusted_qc='1'*25, pressures=np.arange(25)*5)
        response=client.put('/api/upload?filename=spikes.nc', headers=h, content=content)
        assert response.status_code == 200
        return response.json()['id']
    first_id = upload(first, values)
    second_id = upload(second, [20.]*25)
    payload = {'source':'upload', 'upload_id':first_id, 'options':{'method':'spikes'}}
    result = client.post('/api/anomalies', headers=first, json=payload).json()
    assert result['anomaly']['flagged'] == 1 and result['source'] == 'upload'
    assert client.post('/api/anomalies', headers=second, json=payload).status_code == 409
    payload['upload_id'] = second_id
    assert client.post('/api/anomalies', headers=second, json=payload).json()['anomaly']['flagged'] == 0
    result = client.post('/api/chat', headers=first, json={'source':'upload','upload_id':first_id,'question':'Find temperature spikes'}).json()
    assert result['engine'] == 'anomaly' and result['anomaly']['flagged'] == 1
    client.delete('/api/upload', headers=first)
    payload['upload_id'] = first_id
    assert client.post('/api/anomalies', headers=first, json=payload).status_code == 409
    assert hashlib.sha256(app.state.settings.database.read_bytes()).digest() == before


def test_groq_routes_anomalies_to_local_detector_instead_of_inventing_sql(app_client):
    app, client = app_client
    calls = []
    def respond(request):
        calls.append(request)
        plan = {'sql':None,'anomaly':{'variable':'salinity_psu','method':'spikes','min_pressure':100}}
        return httpx.Response(200,json={'choices':[{'message':{'content':json.dumps(plan)}}]})
    app.state.client_factory = lambda key, model: GroqClient('test-key', model, httpx.MockTransport(respond))
    h = session_headers(client)
    response = client.post('/api/chat', headers=h, json={'source':'permanent','question':'Look for isolated salinity spikes above 100 dbar pressure.'})
    assert response.status_code == 200
    assert response.json()['engine'] == 'anomaly'
    assert response.json()['anomaly']['options']['min_pressure'] == 100
    assert len(calls) == 1  # Local grounded summary, no invented LLM anomaly score.
