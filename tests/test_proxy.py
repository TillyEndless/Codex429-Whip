"""Local-only integration tests. No provider credentials or model calls."""
import contextlib
from email.message import Message
import gzip
import http.client
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import logging
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'proxy'))
import whip_proxy as w
import manage as m


class Upstream(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    def log_message(self, *_): pass
    def do_GET(self): self.do_POST()
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        self.server.seen.append((self.path, body, dict(self.headers)))
        number = len(self.server.seen)
        if self.server.stream:
            self.send_response(200)
            self.send_header('Content-Type', 'text/event-stream')
            self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(b'data: first\n\n'); self.wfile.flush()
            self.server.first.set()
            self.server.release.wait(3)
            try: self.wfile.write(b'data: last\n\n'); self.wfile.flush()
            except OSError: pass
            self.close_connection = True
            return
        status = self.server.codes[min(number-1, len(self.server.codes)-1)]
        self.close_connection = True
        self.send_response(status)
        self.send_header('Connection', 'close')
        for key, value in self.server.response_headers.items(): self.send_header(key, value)
        self.send_header('Content-Length', '2')
        self.end_headers()
        try: self.wfile.write(b'OK')
        except OSError: pass


@contextlib.contextmanager
def running(codes=(200,), retry=.035, stream=False, response_headers=None):
    with tempfile.TemporaryDirectory() as directory:
        upstream = ThreadingHTTPServer(('127.0.0.1', 0), Upstream)
        upstream.daemon_threads = True
        upstream.seen = []; upstream.codes = codes; upstream.stream = stream
        upstream.response_headers = response_headers or {}
        upstream.first = threading.Event(); upstream.release = threading.Event()
        settings = w.Settings('http://127.0.0.1:%d/v1/' % upstream.server_port, 'a'*32,
                              port=0, retry_seconds=retry, use_system_proxy=False, data_dir=directory)
        logs = io.StringIO(); logger = logging.getLogger('whip-test-'+directory)
        logger.setLevel(logging.INFO); handler = logging.StreamHandler(logs); logger.addHandler(handler)
        server = w.WhipServer(settings, logger)
        threads = [threading.Thread(target=x.serve_forever, kwargs={'poll_interval': .02}, daemon=True)
                   for x in (upstream, server)]
        for thread in threads: thread.start()
        try: yield upstream, server, logs
        finally:
            upstream.release.set()
            server.shutdown(); upstream.shutdown()
            server.server_close(); upstream.server_close()
            for thread in threads: thread.join(2)
            logger.removeHandler(handler)


def request(server, method='POST', path='/v1/responses', body=b'payload', headers=None):
    conn = http.client.HTTPConnection('127.0.0.1', server.server_port, timeout=3)
    conn.request(method, server.settings.prefix+path, body, headers or {})
    response = conn.getresponse(); result = response.status, response.read(), dict(response.headers)
    conn.close(); return result


def eventually(predicate, timeout=2):
    until = time.monotonic()+timeout
    while time.monotonic() < until:
        if predicate(): return True
        time.sleep(.01)
    return False


class ProxyTests(unittest.TestCase):
    def test_429_replays_exact_auth_gzip_and_path(self):
        with running((429,429,200)) as (up, server, logs):
            payload = gzip.compress(b'private-body-EXAMPLE')
            status, body, _ = request(server, path='/v1/responses?x=1', body=payload,
                headers={'Authorization': 'Bearer TEST-SECRET', 'Content-Encoding': 'gzip',
                         'Proxy-Authorization': 'DO-NOT-FORWARD'})
            self.assertEqual((status,body), (200,b'OK'))
            self.assertEqual(len(up.seen),3)
            for path, received, headers in up.seen:
                self.assertEqual(path, '/v1/responses?x=1'); self.assertEqual(received,payload)
                self.assertEqual(headers.get('Authorization'),'Bearer TEST-SECRET')
                self.assertEqual(headers.get('Content-Encoding'),'gzip')
                self.assertNotIn('Proxy-Authorization', headers)
            self.assertNotIn('TEST-SECRET', logs.getvalue())
            self.assertNotIn('private-body', logs.getvalue())
            self.assertNotIn(server.settings.token, logs.getvalue())
            self.assertEqual(server.health()['rate_limited'],2)

    def test_non_429_is_never_retried(self):
        for code in [200,400,401,403,404,500,502,503]:
            with self.subTest(code=code), running((code,)) as (up, server, _):
                self.assertEqual(request(server)[0],code)
                self.assertEqual(len(up.seen),1)

    def test_production_one_second_floor(self):
        with running((429,200), retry=w.Settings.__dataclass_fields__["retry_seconds"].default) as (up, server, _):
            started = time.monotonic()
            conn = http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=8)
            conn.request('POST',server.settings.prefix+'/v1/responses',b'x')
            r=conn.getresponse(); self.assertEqual(r.status,200); r.read(); conn.close()
            self.assertGreaterEqual(time.monotonic()-started,1)
            self.assertEqual(len(up.seen),2)

    def test_retry_headers(self):
        for key, value, expected in [('Retry-After','.2',1),('Retry-After','9',9),
                ('llm_provider-retry-after','12',12),('x-retry-after','NaN',1),
                ('Retry-After','Thu, 01 Jan 1970 00:02:00 GMT',20)]:
            headers=Message(); headers[key]=value
            self.assertEqual(w.retry_delay(headers,1,100),expected)

    def test_server_delay_applied(self):
        with running((429,200), response_headers={'llm_provider-retry-after':'.15'}) as (_,server,_):
            start=time.monotonic(); self.assertEqual(request(server)[0],200)
            self.assertGreaterEqual(time.monotonic()-start,.15)

    def test_stream_not_buffered(self):
        with running(stream=True) as (up,server,_):
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port,timeout=2)
            conn.request('POST',server.settings.prefix+'/v1/responses',b'x')
            r=conn.getresponse()
            self.assertEqual(r.readline(),b'data: first\n')
            self.assertFalse(up.release.is_set())
            up.release.set(); self.assertIn(b'data: last',r.read()); conn.close()
            self.assertEqual(len(up.seen),1)

    def test_disconnect_cancels_retry(self):
        with running((429,),retry=1) as (up,server,_):
            s=socket.create_connection(('127.0.0.1',server.server_port))
            s.sendall(('POST '+server.settings.prefix+'/v1/responses HTTP/1.1\r\nHost: 127.0.0.1:'+str(server.server_port)+'\r\nContent-Length: 1\r\n\r\nx').encode())
            self.assertTrue(eventually(lambda: server.health()['rate_limited']==1))
            s.close()
            self.assertTrue(eventually(lambda: server.health()['cancelled']==1))
            self.assertEqual(server.health()['active'],0); self.assertEqual(len(up.seen),1)

    def test_chunked_replay(self):
        with running((429,200)) as (up,server,_):
            conn=http.client.HTTPConnection('127.0.0.1',server.server_port)
            conn.request('POST',server.settings.prefix+'/v1/responses',iter([b'abc',b'def']),encode_chunked=True)
            r=conn.getresponse(); self.assertEqual(r.status,200); r.read(); conn.close()
            self.assertEqual([x[1] for x in up.seen],[b'abcdef']*2)

    def test_deny_invalid_origin_host_nonce_and_path(self):
        with running() as (up,server,_):
            for path, headers, expected in [('/wrong/v1/responses',{},403),
                    (server.settings.prefix+'/v1/responses',{'Origin':''},403),
                    (server.settings.prefix+'/v1/responses',{'Host':'attacker.test'},403),
                    (server.settings.prefix+'/outside',{},404)]:
                conn=http.client.HTTPConnection('127.0.0.1',server.server_port)
                conn.request('POST',path,b'',headers); r=conn.getresponse()
                self.assertEqual(r.status,expected); r.read(); conn.close()
            self.assertEqual(up.seen,[])

    def test_deny_ambiguous_framing(self):
        with running() as (up,server,_):
            for framing in ['Content-Length: 0\r\nContent-Length: 0',
                            'Content-Length: 0\r\nTransfer-Encoding: chunked',
                            'Transfer-Encoding: gzip', 'Content-Length: +1']:
                with socket.create_connection(('127.0.0.1',server.server_port)) as s:
                    raw='POST '+server.settings.prefix+'/v1/responses HTTP/1.1\r\nHost: 127.0.0.1:'+str(server.server_port)+'\r\n'+framing+'\r\n\r\n'
                    s.sendall(raw.encode()); self.assertIn(b' 400 ',s.recv(4096).split(b'\r\n')[0])
            self.assertEqual(up.seen,[])

    def test_connect_proxy_tls_and_credentials_isolated(self):
        settings=w.Settings('https://provider.example/v1/','a'*32)
        with patch.object(w.urllib.request,'proxy_bypass',return_value=False), \
             patch.object(w.urllib.request,'getproxies',return_value={'https':'http://user:pass@proxy.example:8080'}), \
             patch.object(w.http.client,'HTTPSConnection') as factory:
            conn,target,host,extra=w.upstream_connection(settings,'/v1/responses?x=1')
            self.assertEqual(factory.call_args.args,('proxy.example',8080))
            self.assertEqual(factory.call_args.kwargs['context'].verify_mode,w.ssl.CERT_REQUIRED)
            self.assertTrue(factory.call_args.kwargs['context'].check_hostname)
            self.assertIn('Proxy-Authorization',conn.set_tunnel.call_args.kwargs['headers'])
            self.assertEqual(extra,{}); self.assertEqual(host,'provider.example')
            self.assertEqual(target,'/v1/responses?x=1')

    def test_settings_reject_unsafe_production_values(self):
        base=dict(upstream='https://provider.example/v1/',token='a'*32,data_dir='/tmp/whip')
        for changes in [dict(retry_seconds=.5),dict(upstream='http://remote.example'),
                        dict(data_dir=''),dict(token='short'),dict(port=0)]:
            with self.assertRaises(ValueError): w.Settings(**(base|changes)).validate()


CONFIG='''model_provider = "custom"
model = "keep-model"
[model_providers.custom]
base_url = "https://provider.example/v1/"
wire_api = "responses"
supports_websockets = false
[model_providers.custom.auth]
command = "keep-command"
args = ["keep-secret"]
[unrelated]
value = 12
'''


class InstallerTests(unittest.TestCase):
    def test_stop_waits_for_launchd_job_removal(self):
        from types import SimpleNamespace
        # Initial print, bootout, still-removing print, absent print.
        results = [SimpleNamespace(returncode=n) for n in (0,0,0,113)]
        with patch.object(m, 'launchctl', side_effect=results) as call, \
             patch.object(m.time, 'sleep') as sleep:
            m.stop_service()
        self.assertEqual([x.args[0] for x in call.call_args_list],
                         ['print','bootout','print','print'])
        sleep.assert_called_once_with(.1)

    def test_edit_preserves_every_other_value(self):
        for table in ['custom','"custom"',"'custom'"]:
            text=CONFIG.replace('[model_providers.custom]', '[model_providers.'+table+']')
            updated=m.edit_provider(text,'custom',{'base_url':'http://127.0.0.1:1/','stream_idle_timeout_ms':m.CLIENT_IDLE_MS})
            expected=tomllib.loads(text); expected['model_providers']['custom'].update(base_url='http://127.0.0.1:1/',stream_idle_timeout_ms=m.CLIENT_IDLE_MS)
            self.assertEqual(tomllib.loads(updated),expected)
            self.assertEqual(m.edit_provider(updated,'custom',{'base_url':'https://provider.example/v1/','stream_idle_timeout_ms':None}),text)

    def test_install_and_disable_preserve_concurrent_edits(self):
        with tempfile.TemporaryDirectory() as d:
            p=m.paths(d); p['config'].parent.mkdir(parents=True); p['config'].write_text(CONFIG)
            with patch.object(m,'start_service'),patch.object(m,'stop_service'), \
                 patch.object(m,'await_health'),patch.object(m,'launchctl'):
                settings=m.install(p)
                parsed=tomllib.loads(p['config'].read_text())
                self.assertEqual(parsed['model'],'keep-model')
                self.assertEqual(parsed['model_providers']['custom']['auth']['args'],['keep-secret'])
                self.assertEqual(parsed['model_providers']['custom']['base_url'],settings.base_url)
                text=p['config'].read_text().replace('value = 12','value = 13').replace(str(m.CLIENT_IDLE_MS),'90000001')
                p['config'].write_text(text); m.disable(p)
                parsed=tomllib.loads(p['config'].read_text())
                self.assertEqual(parsed['unrelated']['value'],13)
                self.assertEqual(parsed['model_providers']['custom']['stream_idle_timeout_ms'],90000001)
                self.assertEqual(parsed['model_providers']['custom']['base_url'],'https://provider.example/v1/')
                self.assertEqual(p['settings'].stat().st_mode&0o777,0o600)
                self.assertEqual(p['data'].stat().st_mode&0o777,0o700)

    def test_failed_health_never_routes_config(self):
        with tempfile.TemporaryDirectory() as d:
            p=m.paths(d); p['config'].parent.mkdir(parents=True); p['config'].write_text(CONFIG)
            with patch.object(m,'start_service'), patch.object(m,'stop_service'), \
                 patch.object(m,'await_health',side_effect=RuntimeError('test failure')):
                with self.assertRaises(RuntimeError): m.install(p)
            self.assertEqual(p['config'].read_text(),CONFIG)

    def test_invalid_settings_leave_no_partial_installation(self):
        with tempfile.TemporaryDirectory() as d:
            p=m.paths(d); p['config'].parent.mkdir(parents=True)
            p['config'].write_text(CONFIG.replace('https://provider.example/v1/','http://remote.example/v1/'))
            with self.assertRaises(ValueError): m.install(p)
            self.assertFalse(p['data'].exists())

    def test_plugin_catalog_merge_and_conflict(self):
        with tempfile.TemporaryDirectory() as d:
            p=m.paths(d); m.write_json(p['catalog'],{'plugins':[{'name':'other','source':{'source':'local','path':'keep'}}]})
            value=m.catalog_value(p); self.assertEqual(len(value['plugins']),2)
            self.assertEqual(value['plugins'][0]['name'],'other')
            m.write_json(p['catalog'],{'plugins':[{'name':m.NAME,'source':{'path':'conflict'}}]})
            with self.assertRaises(ValueError): m.catalog_value(p)

    def test_disable_keeps_user_changed_url(self):
        with tempfile.TemporaryDirectory() as d:
            p=m.paths(d); p['config'].parent.mkdir(parents=True); p['config'].write_text(CONFIG)
            with patch.object(m,'start_service'), patch.object(m,'stop_service'), \
                 patch.object(m,'await_health'),patch.object(m,'launchctl'):
                settings=m.install(p)
                changed=p['config'].read_text().replace(settings.base_url,'https://new.example/v1/')
                p['config'].write_text(changed); m.disable(p)
                self.assertEqual(p['config'].read_text(),changed)

if __name__=='__main__': unittest.main()
