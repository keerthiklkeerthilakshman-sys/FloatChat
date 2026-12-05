import hashlib
import json
import time

import httpx
import pytest

from app.llm import GroqClient
from conftest import session_headers


def upload(client, headers, content, name='mine.nc'):
    return client.put('/api/upload', params={'filename': name}, headers={**headers, 'Content-Type':'application/octet-stream'}, content=content)


def chat(client, headers, source='permanent', upload_id=None, question='Summarize this dataset'):
    return client.post('/api/chat', headers=headers, json={'question': question, 'source': source, 'upload_id': upload_id})


def test_source_isolation_and_upload_never_changes_disk(app_client, make_nc):
    app, client = app_client
    one, two = session_headers(client), session_headers(client)
    path = app.state.settings.database
    before_files = sorted(str(p) for p in path.parent.iterdir())
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    a = upload(client, one, make_nc(temperatures=(10,20,30))).json()
    b = upload(client, two, make_nc(temperatures=(50,60,70)), 'other.nc').json()
    assert chat(client, one).json()['rows'][0]['mean_temperature_c'] == 2
    assert chat(client, one, 'upload', a['id']).json()['rows'][0]['mean_temperature_c'] == 20
    assert chat(client, two, 'upload', b['id']).json()['rows'][0]['mean_temperature_c'] == 60
    assert chat(client, two, 'upload', a['id']).status_code == 409
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert sorted(str(p) for p in path.parent.iterdir()) == before_files
    assert client.delete('/api/upload', headers=one).status_code == 200
    assert chat(client, one, 'upload', a['id']).status_code == 409
    assert chat(client, two, 'upload', b['id']).status_code == 200
    assert chat(client, one).json()['rows'][0]['observations'] == 3


def test_replacement_and_history_separation(app_client, make_nc):
    app, client = app_client
    h = session_headers(client)
    chat(client, h)
    a = upload(client, h, make_nc()).json()
    chat(client, h, 'upload', a['id'])
    session = app.state.sessions.get(h['X-Session-ID'])
    assert len(session.history['permanent']) == 1 and len(session.history['upload']) == 1
    b = upload(client, h, make_nc(temperatures=(70,80,90))).json()
    assert session.history['upload'] == []
    assert len(session.history['permanent']) == 1
    assert chat(client, h, 'upload', a['id']).status_code == 409
    assert chat(client, h, 'upload', b['id']).json()['rows'][0]['mean_temperature_c'] == 80


def test_invalid_oversized_upload_does_not_replace_valid_file(app_client, make_nc):
    app, client = app_client
    h = session_headers(client)
    a = upload(client, h, make_nc()).json()
    assert upload(client, h, b'bad file').status_code == 422
    assert upload(client, h, make_nc(), 'bad.txt').status_code == 422
    app.state.settings.max_upload_bytes = 10
    assert upload(client, h, make_nc()).status_code == 413
    assert chat(client, h, 'upload', a['id']).json()['rows'][0]['mean_temperature_c'] == 20


def test_expiry_disposes_memory_and_keys(app_client, make_nc):
    app, client = app_client
    h = session_headers(client)
    upload(client, h, make_nc())
    session = app.state.sessions.get(h['X-Session-ID'])
    session.api_key = 'fake-key'
    session.touched = time.monotonic() - app.state.settings.session_seconds - 1
    app.state.sessions.cleanup()
    assert session.connection is None and session.api_key == '' and session.history == {}
    assert client.get('/api/session', headers=h).status_code == 410


def test_no_silent_ai_fallback_and_empty_filters(app_client):
    app, client = app_client
    h = session_headers(client)
    result = chat(client, h, question='What about April 1998?').json()
    assert result['kind'] == 'clarification' and 'Groq' in result['answer']
    result = chat(client, h, question="What's the temperature near the equator in March?").json()
    assert result['rows'][0]['mean_temperature_c'] == 2
    assert result['engine'] == 'example'


def test_groq_contract_repair_and_result_summary(app_client):
    app, client = app_client
    h = session_headers(client)
    payloads = []

    def handler(request):
        assert request.url.host == 'api.groq.com'
        assert request.headers['authorization'] == 'Bearer test-key'
        body = json.loads(request.content)
        payloads.append(json.loads(body['messages'][1]['content']))
        if len(payloads) == 1:
            content = {'sql':'SELECT wrong_column FROM observations', 'chart':'none'}
        elif len(payloads) == 2:
            content = {'sql':'SELECT AVG(temperature_c) AS mean_temperature_c FROM observations', 'chart':'none', 'assumptions':['All pressures.']}
        else:
            content = {'answer':'The mean temperature in the permanent ARGO collection is 2 °C.'}
        return httpx.Response(200, json={'choices':[{'message':{'content':json.dumps(content)}}]})

    app.state.client_factory = lambda key, model: GroqClient(key, model, httpx.MockTransport(handler))
    response = client.put('/api/settings', headers=h, json={'api_key':'test-key','model':'openai/gpt-oss-120b'})
    assert 'test-key' not in response.text
    result = chat(client, h, question='What is the mean temperature?').json()
    assert result['engine'] == 'groq'
    assert result['rows'][0]['mean_temperature_c'] == 2
    assert '2 °C' in result['answer']
    assert 'previous_query_error' in payloads[1]
    assert payloads[2]['result_preview'] == [{'mean_temperature_c':2}]
    assert 'relevant_examples' in payloads[0]


def test_groq_auth_failure_is_explicit(app_client):
    app, client = app_client
    h = session_headers(client)
    app.state.client_factory = lambda key, model: GroqClient(key, model, httpx.MockTransport(lambda req:httpx.Response(401)))
    client.put('/api/settings', headers=h, json={'api_key':'bad-key','model':'openai/gpt-oss-120b'})
    result = chat(client, h)
    assert result.status_code == 502 and 'rejected' in result.json()['detail']


def test_origin_and_session_boundary(app_client):
    app, client = app_client
    assert client.post('/api/session', headers={'origin':'https://evil.example'}).status_code == 403
    assert chat(client, {'X-Session-ID':'not-a-session'}).status_code == 410
    assert client.get('/api/catalog').headers['cache-control'] == 'no-store'
