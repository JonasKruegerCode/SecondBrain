"""Bounded HTTP measurements shared by the wiki REST and Streamable HTTP services."""

import asyncio
import json
import logging
import os
import secrets
import time
from contextlib import suppress
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import httpx
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

logger = logging.getLogger(__name__)
_METHODS = {'GET', 'POST', 'DELETE', 'HEAD', 'PUT', 'PATCH', 'OPTIONS'}
_ROUTES = {
    'pages', 'search', 'graph', 'groups', 'resolve-links', 'index-status', 'delivery-status', 'chat'
}


def route_name(path: str, role: str) -> str:
    if role == 'mcp':
        return '/mcp' if path.rstrip('/') == '/mcp' else '/other'
    parts = path.rstrip('/').split('/')
    if parts[:3] == ['', 'api', 'wiki'] and len(parts) >= 4 and parts[3] in _ROUTES:
        if len(parts) == 4:
            return '/api/wiki/' + parts[3]
        if parts[3] == 'pages':
            base = '/api/wiki/pages/{id}'
            if len(parts) == 5:
                return base
            if len(parts) == 6 and parts[5] in {'neighbors', 'backlinks', 'history'}:
                return base + '/' + parts[5]
    return '/other'


class Event(NamedTuple):
    trace: str
    method: str
    route: str
    status: int
    start: int
    duration: int


def attribute(key: str, value: str | int) -> dict[str, Any]:
    field = 'intValue' if isinstance(value, int) else 'stringValue'
    return {'key': key, 'value': {field: str(value)}}


def batches(events: list[Event], role: str, stage: str) -> dict[str, Any]:
    labels = [attribute('service.name', 'secondbrain-' + role)]
    if stage in {'production', 'test', 'development', 'staging'}:
        labels.append(attribute('deployment.environment.name', stage))
    resource = {'attributes': labels}
    logs, spans = [], []
    groups: dict[tuple[str, str, int], dict[str, Any]] = {}
    for e in events:
        name = f'{e.method} {e.route}'
        tags = [attribute('http.request.method', e.method), attribute('http.route', e.route),
                attribute('http.response.status_code', e.status)]
        ids = {'traceId': e.trace, 'spanId': e.trace[:16], 'attributes': tags}
        end = e.start + e.duration
        spans.append({**ids, 'kind': 2, 'name': name, 'startTimeUnixNano': str(e.start),
                      'endTimeUnixNano': str(end), 'status': {'code': 2 if e.status >= 500 else 0}})
        level = 17 if e.status >= 500 else 13 if e.status >= 400 else 9
        logs.append({**ids, 'timeUnixNano': str(end), 'severityNumber': level,
                     'body': {'stringValue': name}})
        point = groups.setdefault((e.method, e.route, e.status), {
            'attributes': tags, 'count': '0', 'sum': 0.0, 'startTimeUnixNano': str(e.start),
            'timeUnixNano': str(end)})
        point['count'] = str(int(point['count']) + 1)
        point['bucketCounts'] = [point['count']]
        point['sum'] += e.duration / 1e9
        point['startTimeUnixNano'] = str(min(e.start, int(point['startTimeUnixNano'])))
        point['timeUnixNano'] = str(max(end, int(point['timeUnixNano'])))
    metric = {'name': 'http.server.request.duration', 'unit': 's', 'histogram': {
        'aggregationTemporality': 1, 'dataPoints': list(groups.values())}}
    return {
        'logs': {'resourceLogs': [{'resource': resource, 'scopeLogs': [{'logRecords': logs}]}]},
        'traces': {'resourceSpans': [{'resource': resource, 'scopeSpans': [{'spans': spans}]}]},
        'metrics': {'resourceMetrics': [
            {'resource': resource, 'scopeMetrics': [{'metrics': [metric]}]}
        ]},
    }


def endpoint(value: str) -> str:
    try:
        url = urlsplit(value)
        if (url.scheme in {'http', 'https'} and url.hostname and url.username is None
                and url.port != 0 and not url.query and not url.fragment):
            return value.rstrip('/')
    except ValueError:
        pass
    return ''


class Measurements:
    def __init__(self, app: ASGIApp, role: str) -> None:
        self.app = app
        self.role = role
        self.target = endpoint(os.getenv('OTEL_EXPORTER_OTLP_ENDPOINT', ''))
        self.stage = os.getenv('OTEL_DEPLOYMENT_ENVIRONMENT', '')
        self.queue: asyncio.Queue[Event] = asyncio.Queue(512)
        self.dropped = 0
        self.worker: asyncio.Task[None] | None = None

    async def export(self) -> None:
        warn_after = 0.0
        async with httpx.AsyncClient(
            timeout=2, trust_env=False, follow_redirects=False,
            headers={'Accept-Encoding': 'identity'},
        ) as client:
            while True:
                events = [await self.queue.get()]
                await asyncio.sleep(.2)
                while len(events) < 64 and not self.queue.empty():
                    events.append(self.queue.get_nowait())
                failed = []
                for signal, payload in batches(events, self.role, self.stage).items():
                    try:
                        url = f'{self.target}/v1/{signal}'
                        async with (
                            asyncio.timeout(3),
                            client.stream('POST', url, json=payload) as r,
                        ):
                            body = bytearray()
                            async for chunk in r.aiter_raw():
                                body.extend(chunk)
                                if len(body) > 8192:
                                    break
                            if (r.status_code == 200 and len(body) <= 8192
                                    and not json.loads(body or b'{}').get('partialSuccess')):
                                continue
                    except (
                        httpx.HTTPError, httpx.InvalidURL, TimeoutError, ValueError,
                        AttributeError, RecursionError,
                    ):
                        pass
                    failed.append(signal)
                if (failed or self.dropped) and time.monotonic() >= warn_after:
                    logger.warning('OTLP failed signals=%s dropped=%d', failed, self.dropped)
                    self.dropped = 0
                    warn_after = time.monotonic() + 60
                for _ in events:
                    self.queue.task_done()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'lifespan' and self.target:
            self.queue = asyncio.Queue(512)
            self.worker = asyncio.create_task(self.export())
            try:
                await self.app(scope, receive, send)
            finally:
                with suppress(TimeoutError):
                    await asyncio.wait_for(self.queue.join(), 2)
                self.worker.cancel()
                with suppress(asyncio.CancelledError):
                    await self.worker
                self.worker = None
            return
        if scope['type'] != 'http' or scope['path'] == '/api/wiki/health':
            await self.app(scope, receive, send)
            return
        if (self.role == 'mcp' and scope['path'] == '/healthz' and scope['method'] == 'GET'
                and (scope.get('client') or ('',))[0] in ('127.0.0.1', '::1')):
            await Response(status_code=204)(scope, receive, send)
            return
        status = 500
        start = time.time_ns()
        tick = time.monotonic_ns()

        async def observe(message: Message) -> None:
            nonlocal status
            if message['type'] == 'http.response.start':
                status = message['status']
            await send(message)

        try:
            await self.app(scope, receive, observe)
        except Exception:
            status = 500
            raise
        finally:
            method = scope['method']
            if method in _METHODS:
                duration = time.monotonic_ns() - tick
                trace = secrets.token_hex(16)
                route = route_name(scope['path'], self.role)
                with suppress(OSError):
                    print(f'VPS_HTTP v1 {trace} {method} {status} {duration/1e9:.3f}', flush=True)
                if self.worker and not self.worker.done():
                    try:
                        self.queue.put_nowait(Event(trace, method, route, status, start, duration))
                    except asyncio.QueueFull:
                        self.dropped += 1
