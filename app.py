"""Run KnowledgeTree AI on a private loopback HTTP listener."""
import argparse
import hmac
import json
import os
import re
import secrets
import sqlite3
import zipfile
import zlib
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import parse_qs, urlsplit
from xml.etree.ElementTree import ParseError

from engine import Matcher, connect, detail, hash_text, index, initialize, save_leaf, set_topic, topics, tree
from imports import LIMIT, import_rows
from paste_queue import PasteQueue, process_paste

HOST = '127.0.0.1:8765'
ORIGIN = 'http://' + HOST
EXTENSION = re.compile(r'chrome-extension://[a-p]{32}')
EXTENSION_ENDPOINTS = {'/api/capture', '/api/paste', '/api/paste/jobs', '/api/paste/status'}
CHAT_ID = re.compile(r'[a-zA-Z0-9-]{8,120}')
JOB_ID = re.compile(r'[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}')
UI = Path(__file__).with_name('ui')
ASSETS = {'/': ('index.html', 'text/html'), '/ui.js': ('ui.js', 'text/javascript'),
          '/style.css': ('style.css', 'text/css')}


class Handler(BaseHTTPRequestHandler):
    server_version = 'KnowledgeTree'
    sys_version = ''

    def setup(self):
        super().setup()
        self.connection.settimeout(20)

    def log_message(self, format, *args):
        pass

    def send(self, status, body=b'', kind='application/json', cors=None):
        self.send_response(status)
        self.send_header('Content-Type', kind + '; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Cross-Origin-Resource-Policy', 'same-origin' if not cors else 'cross-origin')
        self.send_header('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
        if cors:
            self.send_header('Access-Control-Allow-Origin', cors)
            self.send_header('Access-Control-Allow-Headers', 'authorization, content-type')
            self.send_header('Access-Control-Allow-Methods', 'POST')
            self.send_header('Vary', 'Origin')
        self.end_headers()
        self.wfile.write(body)

    def result(self, data, status=200, cors=None):
        self.send(status, json.dumps(data, ensure_ascii=True).encode(), cors=cors)

    def host_ok(self):
        if self.headers.get('Host') != HOST:
            self.result({'error': '请通过 127.0.0.1:8765 打开'}, 403)
            return False
        return True

    def do_OPTIONS(self):
        if not self.host_ok():
            return
        origin = self.headers.get('Origin', '')
        if self.path in EXTENSION_ENDPOINTS and EXTENSION.fullmatch(origin):
            self.send(204, cors=origin)
        else:
            self.result({'error': '来源不受信任'}, 403)

    def do_GET(self):
        if not self.host_ok():
            return
        url = urlsplit(self.path)
        if url.path != '/' and (self.headers.get('Sec-Fetch-Site') in ('cross-site', 'same-site')
                                or self.headers.get('Origin') not in (None, ORIGIN)):
            self.result({'error': '来源不受信任'}, 403)
            return
        if url.path in ASSETS:
            name, kind = ASSETS[url.path]
            self.send(200, (UI / name).read_bytes(), kind)
            return
        with closing(connect(self.server.database)) as db:
            if url.path == '/api/tree':
                self.result({'nodes': tree(db), 'topics': topics(db), 'model': self.server.model})
            elif url.path == '/api/detail':
                params = parse_qs(url.query)
                try:
                    offset = max(0, int(params.get('offset', ['0'])[0]))
                    if offset > 100_000:
                        raise ValueError()
                    self.result({'notes': detail(db, params.get('path', [''])[0], offset)})
                except ValueError:
                    self.result({'error': '页码无效'}, 400)
            else:
                self.result({'error': '路径不存在'}, 404)

    def body(self, limit):
        if self.headers.get('Transfer-Encoding') is not None:
            raise ValueError('请求编码不受支持')
        size = int(self.headers.get('Content-Length', '0'))
        if not 0 < size <= limit:
            raise ValueError('文件为空或超过大小限制')
        data = self.rfile.read(size)
        if len(data) != size:
            raise ValueError('请求体不完整')
        return data

    def do_POST(self):
        if not self.host_ok():
            return
        origin = self.headers.get('Origin', '')
        extension_request = self.path in EXTENSION_ENDPOINTS
        cors = origin if extension_request and EXTENSION.fullmatch(origin) else None
        token = self.headers.get('Authorization', '')
        authorized = (cors and hmac.compare_digest(token.encode(), ('Bearer ' + self.server.token).encode())) if extension_request else origin == ORIGIN
        if not authorized:
            self.result({'error': '来源或配对密钥无效'}, 403, cors)
            return
        try:
            with closing(connect(self.server.database)) as db:
                if self.path == '/api/topic':
                    set_topic(db, json.loads(self.body(12_000)))
                    self.result({'ok': True})
                elif self.path == '/api/leaf':
                    data = json.loads(self.body(32_000))
                    if not isinstance(data, dict):
                        raise ValueError('请求格式无效')
                    save_leaf(db, data.get('path'), data.get('action'), data.get('text'), data.get('fingerprint'))
                    self.result({'ok': True})
                elif self.path == '/api/capture':
                    data = json.loads(self.body(900_000))
                    if (not isinstance(data, dict) or not isinstance(data.get('id'), str)
                            or not CHAT_ID.fullmatch(data['id']) or not isinstance(data.get('turns'), list)
                            or not 1 <= len(data['turns']) <= 8):
                        raise ValueError('浏览器采集格式无效')
                    self.result(index(db, Matcher(topics(db)), 'chat:' + data['id'],
                                      data['turns'], self.server.model, getattr(self.server, 'daily_limit', 100)), cors=cors)
                elif self.path in ('/api/paste', '/api/paste/jobs', '/api/paste/status'):
                    data = json.loads(self.body(160_000 if self.path != '/api/paste/status' else 500))
                    if not isinstance(data, dict):
                        raise ValueError('粘贴请求格式无效')
                    if self.path != '/api/paste':
                        job_id = data.get('job_id')
                        if not isinstance(job_id, str) or not JOB_ID.fullmatch(job_id):
                            raise ValueError('任务编号无效')
                        if self.path == '/api/paste/status':
                            self.result(self.server.paste_queue.status(db, job_id), cors=cors)
                            return
                    answer = data.get('answer')
                    if not isinstance(answer, str) or not answer.strip() or len(answer) > 24_000:
                        raise ValueError('粘贴的回答格式无效')
                    if self.path == '/api/paste/jobs':
                        self.result(self.server.paste_queue.enqueue(db, job_id, answer.strip()), 202, cors)
                    else:
                        result = process_paste(db, answer.strip(), self.server.model, getattr(self.server, 'daily_limit', 100))
                        self.result(result, cors=cors)
                elif self.path == '/api/import':
                    name = parse_qs(urlsplit(self.headers.get('X-Knowledge-File', '')).query).get('name', [''])[0]
                    raw = self.body(LIMIT)
                    file_id = 'file:' + hash_text(PurePosixPath(name).name.casefold())
                    matcher = Matcher(topics(db))
                    totals = dict(updated=0, unchanged=0, ignored=0, failed=0, deferred=0)
                    for source, turns in import_rows(name, raw):
                        if not turns and source is None:
                            totals['failed'] += 1
                            continue
                        result = index(db, matcher, source or file_id, turns, self.server.model, getattr(self.server, 'daily_limit', 100))
                        for key, value in result.items():
                            totals[key] += value
                    self.result(totals)
                else:
                    self.result({'error': '路径不存在'}, 404, cors)
        except (ValueError, zipfile.BadZipFile, ParseError, KeyError, RuntimeError, RecursionError, zlib.error) as error:
            if self.path == '/api/leaf' and isinstance(error, ValueError):
                self.result({'error': str(error)}, 400)
                return
            self.result({'error': '请求或文件无法解析。请检查格式、内容与大小限制。'}, 400, cors)
        except LookupError as error:
            self.result({'error': str(error)}, 404, cors)
        except (sqlite3.Error, OSError):
            self.result({'error': '本地处理失败，请稍后重试。'}, 503, cors)


def pairing_token(path):
    try:
        with path.open('x', encoding='ascii') as output:
            output.write(secrets.token_urlsafe(32))
    except FileExistsError:
        pass
    token = path.read_text(encoding='ascii').strip()
    if not re.fullmatch(r'[A-Za-z0-9_-]{43}', token):
        raise ValueError('配对密钥文件格式无效')
    return token


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--data-dir', type=Path, default=Path.home() / '.knowledge-tree-ai')
    parser.add_argument('--ollama', help='可选的本地 Ollama 模型。启动 Ollama 时需设置 OLLAMA_NO_CLOUD=1。')
    parser.add_argument('--daily-model-calls', type=int, default=100, help='每日模型批次数上限，默认 100')
    args = parser.parse_args()
    if not 1 <= args.daily_model_calls <= 10000:
        parser.error('每日模型批次数须在 1 到 10000 之间')
    if args.ollama and (not re.fullmatch(r'[a-zA-Z0-9_:.\-/]{1,100}', args.ollama) or 'cloud' in args.ollama.lower()):
        parser.error('请输入本地模型名称')
    os.umask(0o077)
    args.data_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    database = args.data_dir / 'knowledge.sqlite'
    initialize(database)
    with ThreadingHTTPServer(('127.0.0.1', 8765), Handler) as server:
        server.database = database
        server.token = pairing_token(args.data_dir / 'pairing-token')
        server.model = args.ollama
        server.daily_limit = args.daily_model_calls
        server.paste_queue = PasteQueue(database, server.model, server.daily_limit)
        print(f'知识树：{ORIGIN}', flush=True)
        print(f'浏览器扩展配对密钥：{server.token}', flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.paste_queue.close()


if __name__ == '__main__':
    main()
