import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from second_brain.wiki.api import create_app
from second_brain.wiki.mcp import create_http_app
from second_brain.wiki.store import WikiStore
from second_brain.wiki.telemetry import Event, batches, endpoint, route_name


def test_route_and_batch() -> None:
    assert route_name('/api/wiki/pages/private/history','api') == '/api/wiki/pages/{id}/history'
    assert route_name('/api/wiki/pages/private/secret','api') == '/other'
    assert route_name('/mcp/', 'mcp') == '/mcp'
    for value in ('', 'http://user@host', 'https://host?q=1', 'file:///path', 'http://host:99999'):
        assert not endpoint(value)
    event = Event('a'*32,'GET','/other',503,100,200000000)
    data = batches([event,event], 'api','test')
    metrics = data['metrics']['resourceMetrics'][0]['scopeMetrics'][0]['metrics']
    point = metrics[0]['histogram']['dataPoints'][0]
    assert point['count'] == '2' and point['sum'] == .4
    assert data['logs']['resourceLogs'][0]['scopeLogs'][0]['logRecords'][0]['severityNumber']==17
    assert data['traces']['resourceSpans'][0]['scopeSpans'][0]['spans'][0]['status']['code']==2


@pytest.mark.parametrize('role',['api','mcp'])
def test_private_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, role: str, capsys: pytest.CaptureFixture[str]
) -> None:
    received: dict[str, Any] = {}
    class Collector(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_POST(self) -> None:
            received[self.path] = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{}')

    with ThreadingHTTPServer(('127.0.0.1',0),Collector) as server:
        thread = threading.Thread(target=server.serve_forever,args=(.02,),daemon=True)
        thread.start()
        try:
            monkeypatch.setenv('OTEL_EXPORTER_OTLP_ENDPOINT', f'http://127.0.0.1:{server.server_port}')
            monkeypatch.setenv('OTEL_DEPLOYMENT_ENVIRONMENT','test')
            app = (
                create_app(tmp_path, 'private') if role == 'api'
                else create_http_app(WikiStore(tmp_path), 'private')
            )
            with TestClient(
                app, base_url='http://localhost:8000', client=('127.0.0.1', 1234)
            ) as client:
                if role=='mcp':
                    assert client.get('/healthz').status_code==204
                else:
                    assert client.get('/api/wiki/health').status_code==401
                path = '/api/wiki/pages/secret-page' if role=='api' else '/mcp'
                response = client.post(
                    path + '?api_key=secret-query', content='private text',
                    headers={'authorization': 'Bearer secret-header'},
                )
                assert response.status_code==401
                until=time.monotonic()+3
                while len(received)<3 and time.monotonic()<until:
                    time.sleep(.02)
        finally:
            server.shutdown()
            thread.join()
    assert set(received)=={'/v1/logs','/v1/metrics','/v1/traces'}
    logs=received['/v1/logs']['resourceLogs'][0]['scopeLogs'][0]['logRecords']
    spans=received['/v1/traces']['resourceSpans'][0]['scopeSpans'][0]['spans']
    assert len(logs)==len(spans)==1
    assert logs[0]['traceId']==spans[0]['traceId']
    assert logs[0]['severityNumber']==13
    text=json.dumps(received)
    assert 'secondbrain-'+role in text
    stdout=capsys.readouterr().out
    assert stdout.count('VPS_HTTP v1')==1
    for item in ['secret-', 'private', '127.0.0.1', 'api_key']:
        assert item not in text+stdout
