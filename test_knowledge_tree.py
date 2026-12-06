import http.client
import io
import json
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import HOST, ORIGIN, Handler, ThreadingHTTPServer
from engine import Matcher, connect, detail, index, initialize, save_leaf, semantic_record, set_topic, topics, tree
from imports import import_rows
from paste_queue import PasteQueue, process_paste
from semantic import ModelUnavailable


class KnowledgeTreeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'test.sqlite'
        initialize(self.path)
        self.db = connect(self.path)
        self.addCleanup(self.db.close)

    def index(self, *turns, source='chat:test-chat-id'):
        return index(self.db, Matcher(topics(self.db)), source, turns)

    def paths(self):
        return [item['path'] for item in tree(self.db)]

    def test_new_edit_duplicate_and_distinct_sources(self):
        turn = {'id': 'm1', 'prompt': 'Explain Angular OnPush', 'answer': 'Angular OnPush limits which views change detection checks.'}
        self.assertEqual(self.index(turn)['updated'], 1)
        self.assertEqual(self.index(turn)['unchanged'], 1)
        self.index(turn, source='chat:second-id')
        path = 'Frontend/Angular/Change Detection'
        self.assertEqual(detail(self.db, path, 0)[0]['sources'], 2)
        self.index({**turn, 'answer': 'Angular OnPush views are checked when a bound input changes.'})
        self.assertEqual(len(detail(self.db, path, 0)), 2)

    def test_allowlist_disabled_custom_aws_and_privacy(self):
        self.index({'prompt': 'what should I order for dinner', 'answer': 'Angular is also what this food ordering site uses.'})
        self.index({'prompt': 'Angular API key is <secret>', 'answer': 'Angular OnPush explanation is filtered.'})
        self.assertFalse(self.paths())
        self.index({'prompt': 'AWS Lambda serverless', 'answer': 'AWS Lambda is a serverless compute service.'})
        self.assertIn('AWS/Compute/Services', self.paths())
        self.assertFalse(any(path.startswith('Azure/') for path in self.paths()))
        set_topic(self.db, {'name': 'AWS', 'enabled': False, 'keywords': []})
        self.assertFalse(self.paths())
        set_topic(self.db, {'name': 'Kubernetes', 'enabled': True, 'keywords': ['kubectl']})
        self.index({'prompt': 'what is kubectl', 'answer': 'The kubectl command talks to the Kubernetes API.'})
        self.assertIn('Kubernetes/自定义/知识摘录', self.paths())

    def test_sources_active_branch_zip_and_docx(self):
        user = {'author': {'role': 'user'}, 'id': 'p', 'content': {'parts': ['Azure Functions']}}
        assistant = {'author': {'role': 'assistant'}, 'id': 'a', 'content': {'parts': ['Azure Functions run on demand.']}}
        alt = {**assistant, 'id': 'b', 'content': {'parts': ['AWS Lambda is a different reply.']}}
        row = {'conversation_id': 'test-chat-id', 'current_node': 'a', 'mapping': {
            'p': {'message': user}, 'a': {'parent': 'p', 'message': assistant}, 'b': {'parent': 'p', 'message': alt}}}
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('nested/conversations-001.json', json.dumps([row]))
            archive.writestr('../unrelated.txt', 'Ignored')
        source, turns = next(import_rows('data.zip', buffer.getvalue()))
        self.assertEqual(source, 'chat:test-chat-id')
        self.assertEqual(turns, [{'id': 'a', 'prompt': 'Azure Functions', 'answer': 'Azure Functions run on demand.'}])
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Angular OnPush updates a view.</w:t></w:r></w:p></w:body></w:document>')
        _, turns = next(import_rows('chat.docx', buffer.getvalue()))
        self.assertIn('Angular OnPush', turns[0]['answer'])

    def test_markdown_speaker_filter(self):
        data = b'## User\nDinner plans\n\n## ChatGPT\nAngular runs the restaurant website.'
        _, turns = next(import_rows('chat.md', data))
        self.assertEqual(self.index(*turns)['ignored'], 1)


    def test_semantic_context_without_keywords_and_cached_skip(self):
        matcher = Matcher(topics(self.db))
        turns = [
            {'id': 'q1', 'prompt': 'We are studying Microsoft’s managed broker. How does one queue work?',
             'answer': 'A producer can leave work for a separate consumer.'},
            {'id': 'q2', 'prompt': 'Can it wait until a worker is free?',
             'answer': 'Yes, the sender leaves the work with the broker. A worker takes it later.'},
            {'id': 'q3', 'prompt': 'Dinner plans', 'answer': 'I would make pasta.'},
        ]
        self.assertFalse(matcher.extract(turns[1]['prompt'], turns[1]['answer']))

        def mock_model(model, paths, hints, records):
            self.assertEqual(records[1]['previous_question'], turns[0]['prompt'])
            return [
                {'record': 0, 'nodes': []},
                {'record': 1, 'nodes': [{
                    'path': paths.index('Azure/Integration'), 'paragraph': 0,
                    'points': ['生产者将消息交给代理。', '消费者空闲后异步处理。'],
                }]},
                {'record': 2, 'nodes': []},
            ]

        with patch('engine.request_decisions', side_effect=mock_model) as call:
            status = index(self.db, matcher, 'chat:example', turns, 'local-model')
            self.assertEqual((status['updated'], status['ignored']), (1, 2))
            self.assertEqual(index(self.db, matcher, 'chat:example', turns, 'local-model')['unchanged'], 3)
            call.assert_called_once()
        note = detail(self.db, 'Azure/Integration', 0)[0]
        self.assertEqual(note['excerpt'], turns[1]['answer'])
        self.assertIn('异步处理', note['summary'])
        self.assertEqual(len(note['summary'].splitlines()), 2)

    def test_long_answers_keep_later_sections_for_summary(self):
        sections = [f'Section {i}: Angular change detection explanation and example.' for i in range(20)]
        data = semantic_record(0, 'Explain Angular OnPush', '\n\n'.join(sections), '')
        self.assertEqual(len(data['paragraphs']), 8)
        self.assertIn(sections[0], data['paragraphs'])
        self.assertIn(sections[-1], data['paragraphs'])
        self.assertTrue(any(part in data['paragraphs'] for part in sections[8:12]))

    def test_semantic_invalid_path_is_deferred_without_keyword_fallback(self):
        matcher = Matcher(topics(self.db))
        turns = [{'id': 'r1', 'prompt': 'Azure Functions', 'answer': 'Azure Functions run on demand.'}]
        with patch('engine.request_decisions', return_value=[
            {'record': 0, 'nodes': [{'path': 9999, 'paragraph': 0, 'points': ['invalid path']}]}
        ]):
            self.assertEqual(index(self.db, matcher, 'chat:example', turns, 'local-model')['deferred'], 1)
        self.assertFalse(self.paths())
        with patch('engine.request_decisions', side_effect=ModelUnavailable):
            self.assertEqual(index(self.db, matcher, 'chat:example', turns, 'local-model')['deferred'], 1)
        with patch('engine.request_decisions', return_value=[{'record': 0, 'nodes': []}]) as call:
            self.assertEqual(index(self.db, matcher, 'chat:example', turns, 'local-model')['ignored'], 1)
            call.assert_called_once()

    def test_leaf_and_note_changes_survive_sync(self):
        path = 'Frontend/Angular/Change Detection'
        first = {'id': 'a', 'prompt': 'Angular OnPush', 'answer': 'Angular OnPush limits change detection.'}
        second = {'id': 'b', 'prompt': 'Angular OnPush', 'answer': 'Angular OnPush can check changed inputs.'}
        self.index(first, second)
        fingerprint = next(n['fingerprint'] for n in detail(self.db, path, 0) if n['excerpt'] == first['answer'])
        save_leaf(self.db, path, 'rename', 'OnPush notes')
        save_leaf(self.db, path, 'edit-note', 'Only use this edited text.', fingerprint)
        self.index(first, source='chat:another-source')
        edited = next(n for n in detail(self.db, path, 0) if n['fingerprint'] == fingerprint)
        self.assertEqual((edited['edited_text'], edited['excerpt'], edited['sources']),
                         ('Only use this edited text.', first['answer'], 2))
        self.assertEqual(next(n['label'] for n in tree(self.db) if n['path'] == path), 'OnPush notes')
        save_leaf(self.db, path, 'delete-note', fingerprint=fingerprint)
        self.index(first, source='chat:third-source')
        self.assertEqual([n['excerpt'] for n in detail(self.db, path, 0)], [second['answer']])
        save_leaf(self.db, path, 'delete')
        self.index(second, source='chat:another-source')
        self.assertNotIn(path, self.paths())


class EndpointTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.server.database = Path(self.directory.name) / 'http.sqlite'
        self.server.token = 'T' * 43
        self.server.model = None
        initialize(self.server.database)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.extension = 'chrome-extension://' + 'a' * 32

    def request(self, method, endpoint, data=None, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port, timeout=4)
        try:
            conn.request(method, endpoint, data, {'Host': HOST, **headers})
            response = conn.getresponse()
            payload = response.read()
            return response.status, dict(response.getheaders()), payload
        finally:
            conn.close()

    def test_capture_pairing_and_import(self):
        data = json.dumps({'id': 'synthetic-chat-id', 'turns': [
            {'id': 'message-1', 'prompt': 'Explain Angular OnPush',
             'answer': 'Angular OnPush limits change detection checks.'},
        ]})
        self.assertEqual(self.request('GET', '/api/tree', Host='untrusted.test')[0], 403)
        self.assertEqual(self.request('POST', '/api/topic', '{}', Origin='https://untrusted.test')[0], 403)
        self.assertEqual(self.request('OPTIONS', '/api/capture', Origin=self.extension)[0], 204)
        self.assertEqual(self.request('POST', '/api/capture', data, Origin=self.extension)[0], 403)
        auth = {'Origin': self.extension, 'Authorization': 'Bearer ' + self.server.token}
        result = self.request('POST', '/api/capture', data, **auth)
        self.assertEqual(result[0], 200)
        self.assertEqual(result[1]['Access-Control-Allow-Origin'], self.extension)
        self.assertEqual(json.loads(result[2])['updated'], 1)
        self.assertEqual(json.loads(self.request('POST', '/api/capture', data, **auth)[2])['unchanged'], 1)
        result = self.request('POST', '/api/import', b'AWS Lambda runs functions on demand.',
                              Origin=ORIGIN, **{'X-Knowledge-File': '?name=note.md'})
        self.assertEqual(json.loads(result[2])['updated'], 1)
        paths = [row['path'] for row in json.loads(self.request('GET', '/api/tree')[2])['nodes']]
        self.assertIn('Frontend/Angular/Change Detection', paths)
        self.assertIn('AWS/Compute/Services', paths)
        path = 'Frontend/Angular/Change Detection'
        payload = json.dumps({'path': path, 'action': 'rename', 'text': 'OnPush notes'})
        self.assertEqual(self.request('POST', '/api/leaf', payload, Origin=self.extension)[0], 403)
        self.assertEqual(self.request('POST', '/api/leaf', payload, Origin=ORIGIN)[0], 200)
        self.assertEqual(self.request('POST', '/api/leaf', json.dumps({'path': path, 'action': 'delete'}), Origin=ORIGIN)[0], 200)
        self.assertEqual(self.request('POST', '/api/leaf', payload, Origin=ORIGIN)[0], 404)

    def test_paste_uses_extension_pairing_without_a_chat_page(self):
        answer = 'Angular OnPush can check a component after an input change.'
        payload = json.dumps({'answer': answer})
        auth = {'Origin': self.extension, 'Authorization': 'Bearer ' + self.server.token}
        self.assertEqual(self.request('OPTIONS', '/api/paste', Origin=self.extension)[0], 204)
        self.assertEqual(self.request('POST', '/api/paste', payload, Origin=self.extension)[0], 403)
        self.assertEqual(self.request('POST', '/api/paste', payload, Origin=ORIGIN)[0], 403)
        self.assertEqual(self.request('POST', '/api/paste', '{"answer":" "}', **auth)[0], 400)
        first = self.request('POST', '/api/paste', payload, **auth)
        self.assertEqual(first[0], 200)
        self.assertEqual(json.loads(first[2])['updated'], 1)
        self.assertEqual(json.loads(self.request('POST', '/api/paste', payload, **auth)[2])['unchanged'], 1)
        body = self.request('GET', '/api/detail?path=Frontend%2FAngular%2FChange%20Detection')[2]
        note = json.loads(body)['notes'][0]
        self.assertEqual(note['excerpt'], answer)
        self.assertTrue(note['source'].startswith('paste:'))

    def test_paste_job_returns_before_processing_and_stores_result(self):
        hold = threading.Event()
        started = threading.Event()
        job_id = '1a234567-1234-4321-9355-123456789abc'
        auth = {'Origin': self.extension, 'Authorization': 'Bearer ' + self.server.token}
        answer = 'Angular OnPush checks a component when its input reference changes.'
        payload = json.dumps({'job_id': job_id, 'answer': answer})
        status_body = json.dumps({'job_id': job_id})

        def slow_paste(*args):
            started.set()
            if not hold.wait(timeout=4):
                raise TimeoutError()
            return process_paste(*args)

        with patch('paste_queue.process_paste', side_effect=slow_paste) as classify:
            self.server.paste_queue = PasteQueue(self.server.database, None, 100)
            try:
                self.assertEqual(self.request('POST', '/api/paste/jobs', payload, Origin=ORIGIN)[0], 403)
                self.assertEqual(self.request('POST', '/api/paste/jobs', payload, **auth)[0], 202)
                self.assertTrue(started.wait(timeout=2))
                result = self.request('POST', '/api/paste/status', status_body, **auth)
                self.assertEqual(json.loads(result[2])['state'], 'running')
                self.assertEqual(self.request('POST', '/api/paste/jobs', payload, **auth)[0], 202)
                hold.set()
                for _ in range(100):
                    result = json.loads(self.request('POST', '/api/paste/status', status_body, **auth)[2])
                    if result['state'] == 'done':
                        break
                    time.sleep(.02)
                self.assertEqual(result['state'], 'done')
                self.assertEqual(result['result']['updated'], 1)
                classify.assert_called_once()
                db = connect(self.server.database)
                try:
                    self.assertIsNone(db.execute('SELECT answer FROM paste_jobs WHERE id=?', (job_id,)).fetchone()[0])
                finally:
                    db.close()
            finally:
                hold.set()
                self.server.paste_queue.close()


if __name__ == '__main__':
    unittest.main()
