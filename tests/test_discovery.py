import hashlib
import time

import httpx
import pytest

from app.discovery import ArgoDiscovery, DiscoveryError, RegionSearch, bounds
from conftest import session_headers
from test_api import chat, upload

REGION = {'latitude': 1, 'longitude': 80, 'radius_km': 250,
          'start_date': '2024-03-01', 'end_date': '2024-03-31'}
HEADER = 'file,date,latitude,longitude\n,UTC,degrees_north,degrees_east\n'
CSV = HEADER + ('aoml/2900001/profiles/D2900001_007.nc,2024-03-01T00:00:00Z,1,80\n'
                'aoml/2900001/profiles/D2900001_008.nc,2024-03-11T00:00:00Z,1.2,80.1\n'
                'incois/2900002/profiles/R2900002_001.nc,2024-03-12T00:00:00Z,1.5,80.2\n')


def service(app, make_nc):
    requested = []
    def handler(req):
        requested.append(str(req.url))
        if req.url.host == 'erddap.ifremer.fr':
            return httpx.Response(200, text=CSV)
        assert req.url.host == 'data-argo.ifremer.fr'
        return httpx.Response(200, content=make_nc())
    app.state.discovery = ArgoDiscovery(httpx.MockTransport(handler))
    return requested


def search(client, h):
    r = client.post('/api/discovery/search', headers=h, json=REGION)
    assert r.status_code == 200, r.text
    return r.json()['floats'][0]['choice_id']


def prepare(client, h, choice, scope='float'):
    return client.post('/api/discovery/prepare', headers=h, json={'choice_id': choice, 'scope': scope})


def test_live_index_contract_groups_dates_and_filters_circle():
    raw = CSV + ('aoml/2900003/profiles/D2900003_001.nc,2024-03-01T00:00:00Z,3.2,82.2\n'
                 'aoml/2900004/profiles/D2900004_001.nc,2023-03-01T00:00:00Z,1,80\n'
                 '../2900005/profiles/D2900005_001.nc,2024-03-01T00:00:00Z,1,80\n')
    svc = ArgoDiscovery(httpx.MockTransport(lambda req: httpx.Response(200, text=raw)))
    result = svc.search(RegionSearch(**REGION))
    assert result['total_floats'] == 2 and result['matching_profiles'] == 3
    f = result['floats'][0]
    assert f['float_id'] == '2900001' and f['matching_profiles'] == 2
    assert f['first_observed'].startswith('2024-03-01')
    assert f['last_observed'].startswith('2024-03-11')
    assert f['path'].endswith('_008.nc')


def test_dateline_and_legacy_longitudes():
    raw = HEADER + ('aoml/2900001/profiles/D2900001_001.nc,2024-03-01T00:00:00Z,0,-179.8\n'
                    'aoml/2900002/profiles/D2900002_001.nc,2024-03-01T00:00:00Z,0,180.2\n')
    svc = ArgoDiscovery(httpx.MockTransport(lambda req: httpx.Response(200, text=raw)))
    region = RegionSearch(**{**REGION, 'latitude': 0, 'longitude': 179.9})
    result = svc.search(region)
    assert result['matching_profiles'] == 2  # repeated interval responses deduplicated
    assert all(abs(f['longitude']+179.8)<.001 for f in result['floats'])
    assert bounds(RegionSearch(**{**REGION, 'latitude': 89.9}))[2] == [(-180,360)]


@pytest.mark.parametrize('status,body', [(404,'Error { message="Your query produced no matching results."; }'), (200,HEADER)])
def test_no_matches(status, body):
    svc = ArgoDiscovery(httpx.MockTransport(lambda req: httpx.Response(status,text=body)))
    assert svc.search(RegionSearch(**REGION))['total_floats'] == 0


@pytest.mark.parametrize('kind', ['redirect','oversized','network','format'])
def test_remote_failures_are_explicit_and_redirects_never_followed(kind):
    calls=[]
    def handler(req):
        calls.append(req)
        if kind=='redirect': return httpx.Response(302,headers={'location':'http://127.0.0.1/private'})
        if kind=='network': raise httpx.ConnectError('offline')
        return httpx.Response(200,content=b'x'*100 if kind=='oversized' else b'<html>error</html>')
    svc=ArgoDiscovery(httpx.MockTransport(handler))
    with pytest.raises(DiscoveryError):
        if kind=='format': svc.search(RegionSearch(**REGION))
        else: svc.download({'path':'aoml/2900001/profiles/D2900001_001.nc'},'float',10)
    assert len(calls)==1


def test_prepare_upload_keeps_permanent_and_sessions_isolated(app_client, make_nc):
    app,client=app_client
    requested=service(app,make_nc)
    one,two=session_headers(client),session_headers(client)
    path=app.state.settings.database
    before=hashlib.sha256(path.read_bytes()).hexdigest()
    files=sorted(path.parent.iterdir())
    old=upload(client,one,make_nc(temperatures=(40,50,60))).json()
    choice=search(client,one)
    assert prepare(client,two,choice).status_code==409
    ready=prepare(client,one,choice).json()
    assert ready['stats']['observations']==3 and ready['provenance']['scope']=='float'
    assert requested[-1].endswith('/aoml/2900001/2900001_prof.nc')
    assert chat(client,one,'upload',old['id']).json()['rows'][0]['mean_temperature_c']==50
    assert chat(client,one,'upload',ready['id']).status_code==409
    assert client.post('/api/discovery/upload',headers=two,json={'ready_id':ready['id']}).status_code==409
    active=client.post('/api/discovery/upload',headers=one,json={'ready_id':ready['id']}).json()
    assert chat(client,one,'upload',active['id']).json()['rows'][0]['mean_temperature_c']==20
    assert chat(client,one,'upload',old['id']).status_code==409
    assert chat(client,one).json()['rows'][0]['mean_temperature_c']==2
    assert chat(client,two).json()['rows'][0]['mean_temperature_c']==2
    assert hashlib.sha256(path.read_bytes()).hexdigest()==before
    assert sorted(path.parent.iterdir())==files
    assert client.post('/api/discovery/upload',headers=one,json={'ready_id':ready['id']}).status_code==409


def test_profile_path_and_new_search_invalidate_ready_file(app_client, make_nc):
    app,client=app_client;requested=service(app,make_nc);h=session_headers(client)
    choice=search(client,h);ready=prepare(client,h,choice,'profile').json()
    assert requested[-1].endswith('/profiles/D2900001_008.nc')
    search(client,h)
    assert prepare(client,h,choice).status_code==409
    assert client.post('/api/discovery/upload',headers=h,json={'ready_id':ready['id']}).status_code==409
    assert app.state.sessions.get(h['X-Session-ID']).pending_connection is None


def test_expiry_removes_prepared_measurements(app_client,make_nc):
    app,client=app_client;service(app,make_nc);h=session_headers(client)
    ready=prepare(client,h,search(client,h)).json()
    s=app.state.sessions.get(h['X-Session-ID']);conn=s.pending_connection
    assert conn is not None
    s.touched=time.monotonic()-app.state.settings.session_seconds-1
    app.state.sessions.cleanup()
    assert s.pending is None and not s.choices
    with pytest.raises(Exception): conn.execute('SELECT 1')


def test_failed_selection_does_not_replace_active_and_cannot_fetch_arbitrary_url(app_client,make_nc):
    app,client=app_client;service(app,make_nc);h=session_headers(client)
    active=upload(client,h,make_nc()).json();choice=search(client,h)
    app.state.discovery=ArgoDiscovery(httpx.MockTransport(lambda req:httpx.Response(200,content=b'not netcdf')))
    assert prepare(client,h,choice).status_code==422
    assert chat(client,h,'upload',active['id']).status_code==200
    assert client.post('/api/discovery/prepare',headers=h,json={'choice_id':choice,'url':'http://localhost/'}).status_code==422
    assert client.post('/api/discovery/search',headers=h,json={**REGION,'start_date':'2025-01-01'}).status_code==422


def test_pending_counts_toward_shared_memory_budget(app_client,make_nc):
    app,client=app_client;service(app,make_nc)
    app.state.settings.max_rows=3
    a,b,c=[session_headers(client) for _ in range(3)]
    assert prepare(client,a,search(client,a)).status_code==200
    assert prepare(client,b,search(client,b)).status_code==200
    assert prepare(client,c,search(client,c)).status_code==409


def test_changed_selection_during_download_cannot_install_stale_file(app_client,make_nc):
    app,client=app_client;service(app,make_nc);h=session_headers(client);choice=search(client,h)
    def download(*args):
        app.state.sessions.get(h['X-Session-ID']).discovery_revision='changed'
        return make_nc(),'2900001_prof.nc','https://data-argo.ifremer.fr/dac/aoml/2900001/2900001_prof.nc'
    app.state.discovery.download=download
    assert prepare(client,h,choice).status_code==409
    assert app.state.sessions.get(h['X-Session-ID']).pending is None
