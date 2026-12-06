"""Local topic matching, incremental indexing, and source-backed notes."""
import hashlib
import json
import re
import sqlite3
import time
from itertools import islice

from semantic import BATCH_SIZE, ModelUnavailable, request_decisions, validate_decisions
from contextlib import closing

from topics import ROOTS, RULES

TURN_LIMIT = 24_000
MODEL_PARAGRAPHS = 8
MODEL_PARAGRAPH_CHARS = 360
SENSITIVE = re.compile(
    r'(?i)\b(?:password|api[ _-]?key|secret[ _-]?key|access[ _-]?token|authorization:\s*bearer|'
    r'ssn|social security number|salary|medical record|asylum|immigration|h-?1b|ead|'
    r'akia[a-z0-9]{16})\b|[\w.+-]+@[\w.-]+\.[a-z]{2,}|\b\d{3}-\d{2}-\d{4}\b|'
    r'\bsk-[\w-]{12,}\b|-----BEGIN [A-Z ]*PRIVATE KEY-----|密码|身份证|庇护|移民|工资'
)
PARAGRAPHS = re.compile(r'\n\s*\n|(?<=[。！？])\s*')
SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
    name TEXT PRIMARY KEY COLLATE NOCASE, enabled INTEGER NOT NULL, keywords TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed (
    source TEXT NOT NULL, turn TEXT NOT NULL, digest TEXT NOT NULL,
    PRIMARY KEY(source, turn)
);
CREATE TABLE IF NOT EXISTS notes (
    source TEXT NOT NULL, turn TEXT NOT NULL, path TEXT NOT NULL, root TEXT NOT NULL,
    excerpt TEXT NOT NULL, summary TEXT, recorded INTEGER NOT NULL,
    UNIQUE(source, turn, path, excerpt)
);
CREATE INDEX IF NOT EXISTS notes_root_path ON notes(root, path);
CREATE INDEX IF NOT EXISTS notes_path ON notes(path);
CREATE TABLE IF NOT EXISTS model_budget(day TEXT PRIMARY KEY, calls INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS leaf_preferences (
    path TEXT PRIMARY KEY, label TEXT, deleted INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS note_preferences (
    path TEXT NOT NULL, fingerprint TEXT NOT NULL, edited_text TEXT, deleted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY(path, fingerprint)
);
"""


def connect(path):
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.create_function('note_fingerprint', 1, hash_text, deterministic=True)
    return db


def initialize(path):
    with closing(connect(path)) as db, db:
        db.execute('PRAGMA journal_mode=WAL')
        db.executescript(SCHEMA)
        db.executemany('INSERT OR IGNORE INTO topics VALUES (?, 1, ?)', [(root, '[]') for root in ROOTS])


def topics(db):
    return [dict(name=r['name'], enabled=bool(r['enabled']), keywords=json.loads(r['keywords']))
            for r in db.execute('SELECT * FROM topics ORDER BY rowid')]


def set_topic(db, data):
    if not isinstance(data, dict):
        raise ValueError('主题格式无效')
    proposed = data.get('name')
    name = proposed.strip() if isinstance(proposed, str) else ''
    keywords = data.get('keywords', [])
    if not re.fullmatch(r'[\w .#+-]{1,50}', name) or not isinstance(keywords, list) or len(keywords) > 25:
        raise ValueError('主题名称或关键词格式无效')
    if any(not isinstance(k, str) or not 1 <= len(k.strip()) <= 60 for k in keywords):
        raise ValueError('关键词必须是 1–60 字符的文本')
    if not isinstance(data.get('enabled'), bool):
        raise ValueError('启用状态格式无效')
    original = db.execute('SELECT name FROM topics WHERE name = ?', (name,)).fetchone()
    if original is None and db.execute('SELECT count(*) FROM topics').fetchone()[0] >= 40:
        raise ValueError('主题最多 40 个')
    with db:
        db.execute("""INSERT INTO topics VALUES (?, ?, ?) ON CONFLICT(name)
                    DO UPDATE SET enabled=excluded.enabled, keywords=excluded.keywords""",
                   (name, data['enabled'], json.dumps(list(dict.fromkeys(k.strip() for k in keywords)), ensure_ascii=False)))


def words_pattern(words):
    parts = []
    for word in words:
        term = re.escape(word)
        if word[0].isascii() and word[0].isalnum():
            term = r'(?<![a-z0-9_])' + term
        if word[-1].isascii() and (word[-1].isalnum() or word[-1] == '#'):
            term += r'(?![a-z0-9_])'
        parts.append(term)
    return re.compile('|'.join(parts), re.I)


class Matcher:
    def __init__(self, config):
        self.config = config
        self.signature = hash_text(json.dumps(config, ensure_ascii=False))
        self.rules = [(path, words_pattern(terms)) for path, terms in RULES.items()]
        self.rules += [(t['name'] + '/自定义/知识摘录', words_pattern(t['keywords']))
                       for t in config if t['keywords']]
        self.enabled = {t['name'] for t in config if t['enabled']}

    def semantic_paths(self):
        paths = [path for path in RULES if path.split('/')[0] in self.enabled]
        return paths + [f'{root}/General/知识摘录' for root in sorted(self.enabled)]

    def extract(self, prompt, answer):
        # Require a topic signal in the user's turn when present. A long assistant
        # answer may contain incidental terms, recommendations, or personal text.
        if not answer or (prompt and SENSITIVE.search(prompt)):
            return []
        signal = prompt or answer
        aws_context = any(pattern.search(signal) for path, pattern in self.rules if path.startswith('AWS/'))
        azure_context = re.search(r'(?i)(?<![a-z])azure(?![a-z])|az-900', signal)
        candidates = [(path, pattern) for path, pattern in self.rules if pattern.search(signal)]
        clean = [p.strip() for p in PARAGRAPHS.split(answer) if len(p.strip()) >= 12 and not SENSITIVE.search(p)]
        results = {}
        for path, pattern in candidates:
            root = path.split('/')[0]
            if root not in self.enabled or (root == 'Azure' and aws_context and not azure_context):
                continue
            excerpts = list(dict.fromkeys(p[:620] for p in clean if pattern.search(p)))
            if excerpts:
                results[path] = excerpts[:2]
        return [(path, excerpt) for path, excerpts in list(results.items())[:8] for excerpt in excerpts]


def hash_text(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def save_leaf(db, path, action, text=None, fingerprint=None):
    if not isinstance(path, str) or not 1 <= len(path) <= 500:
        raise ValueError('知识节点无效')
    if action == 'rename' and (not isinstance(text, str) or not 1 <= len(text.strip()) <= 80):
        raise ValueError('名称须为 1–80 个字符')
    if action == 'edit-note' and (not isinstance(text, str) or not 1 <= len(text.strip()) <= 4000):
        raise ValueError('笔记须为 1–4000 个字符')
    if action not in ('rename', 'delete', 'edit-note', 'delete-note'):
        raise ValueError('操作无效')
    with db:
        db.execute('BEGIN IMMEDIATE')
        if action in ('rename', 'delete'):
            if not db.execute('SELECT 1 FROM notes WHERE path=? LIMIT 1', (path,)).fetchone():
                raise LookupError('知识节点已不存在')
            if action == 'rename':
                db.execute('''INSERT INTO leaf_preferences (path, label) VALUES (?, ?)
                           ON CONFLICT(path) DO UPDATE SET label=excluded.label''', (path, text.strip()))
            else:
                db.execute('''INSERT INTO leaf_preferences (path, deleted) VALUES (?, 1)
                           ON CONFLICT(path) DO UPDATE SET label=NULL, deleted=1''', (path,))
                db.execute('DELETE FROM notes WHERE path=?', (path,))
                db.execute('DELETE FROM note_preferences WHERE path=?', (path,))
            return
        if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
            raise ValueError('笔记标识无效')
        key = (path, fingerprint)
        if not db.execute('SELECT 1 FROM notes WHERE path=? AND note_fingerprint(excerpt)=? LIMIT 1', key).fetchone():
            raise LookupError('笔记已不存在')
        deleted = action == 'delete-note'
        db.execute('''INSERT INTO note_preferences VALUES (?, ?, ?, ?)
                   ON CONFLICT(path, fingerprint) DO UPDATE SET edited_text=excluded.edited_text,
                   deleted=excluded.deleted''', (*key, None if deleted else text.strip(), deleted))
        if deleted:
            db.execute('DELETE FROM notes WHERE path=? AND note_fingerprint(excerpt)=?', key)


def reserve_call(db, daily_limit):
    day = time.strftime('%Y-%m-%d', time.gmtime())
    with db:
        db.execute('INSERT OR IGNORE INTO model_budget VALUES (?, 0)', (day,))
        return bool(db.execute('UPDATE model_budget SET calls=calls+1 WHERE day=? AND calls<?',
                               (day, daily_limit)).rowcount)


def write_notes(db, matcher, source, entry, notes, *, cache_empty=False):
    turn, signature, found = entry['turn'], entry['signature'], entry['found']
    if not notes and not found and not cache_empty:
        return 'ignored'
    with db:
        db.execute('BEGIN IMMEDIATE')
        latest = db.execute('SELECT digest FROM processed WHERE source=? AND turn=?', (source, turn)).fetchone()
        if latest != found:
            return 'unchanged'
        # A changed allowlist invalidates this batch while the model is working.
        if topics(db) != matcher.config:
            return 'deferred'
        db.executemany('''DELETE FROM notes WHERE source=? AND turn=? AND root=? AND NOT EXISTS (
            SELECT 1 FROM note_preferences WHERE note_preferences.path=notes.path
            AND fingerprint=note_fingerprint(notes.excerpt) AND edited_text IS NOT NULL)''',
                       [(source, turn, root) for root in matcher.enabled])
        allowed = [(path, excerpt, summary) for path, excerpt, summary in notes if not db.execute('''
            SELECT 1 FROM leaf_preferences WHERE path=? AND deleted=1
            UNION ALL SELECT 1 FROM note_preferences WHERE path=? AND fingerprint=? AND deleted=1
            LIMIT 1''', (path, path, hash_text(excerpt))).fetchone()]
        db.executemany('INSERT OR IGNORE INTO notes VALUES (?,?,?,?,?,?,?)', [
            (source, turn, path, path.split('/')[0], excerpt, summary, int(time.time()))
            for path, excerpt, summary in allowed
        ])
        db.execute("""INSERT INTO processed VALUES (?,?,?) ON CONFLICT(source, turn)
                    DO UPDATE SET digest=excluded.digest""", (source, turn, signature))
    return 'updated' if allowed else 'ignored'


def semantic_record(record, prompt, answer, previous_prompt):
    if not answer or SENSITIVE.search(prompt):
        return None
    context = previous_prompt if not SENSITIVE.search(previous_prompt) else ''
    paragraphs = []
    for paragraph in PARAGRAPHS.split(answer):
        paragraph = paragraph.strip()
        if len(paragraph) >= 4 and not SENSITIVE.search(paragraph):
            paragraphs.extend(paragraph[start:start + MODEL_PARAGRAPH_CHARS]
                              for start in range(0, len(paragraph), MODEL_PARAGRAPH_CHARS))
    if not paragraphs:
        return None
    if len(paragraphs) > MODEL_PARAGRAPHS:
        last = len(paragraphs) - 1
        paragraphs = [paragraphs[i * last // (MODEL_PARAGRAPHS - 1)] for i in range(MODEL_PARAGRAPHS)]
    return {'record': record, 'question': prompt[:500], 'previous_question': context[:350],
            'paragraphs': paragraphs}


def index(db, matcher, source, turns, model=None, daily_limit=100):
    stats = dict(updated=0, unchanged=0, ignored=0, failed=0, deferred=0)
    paths = matcher.semantic_paths() if model else []
    hints = {topic['name']: [word[:40] for word in topic['keywords'][:5]]
             for topic in matcher.config if topic['enabled'] and topic['keywords']}
    unavailable = False
    previous_prompt = ''
    pending = iter(turns)
    while batch := list(islice(pending, BATCH_SIZE)):
        records = []
        entries = {}
        for number, item in enumerate(batch):
            if not isinstance(item, dict):
                stats['failed'] += 1
                continue
            prompt, answer = item.get('prompt', ''), item.get('answer', '')
            message_id = item.get('id', '')
            context = item.get('previous_prompt', previous_prompt) if model else ''
            if not all(isinstance(value, str) for value in (prompt, answer, message_id, context)):
                stats['failed'] += 1
                continue
            prompt, answer = prompt.strip()[:TURN_LIMIT], answer.strip()[:TURN_LIMIT]
            previous_prompt = prompt
            digest = hash_text(json.dumps([prompt, answer], ensure_ascii=False))
            turn = message_id[:128] or digest
            signature = hash_text(digest + matcher.signature + (f'semantic-v2:{model}:{context[:350]}' if model else ''))
            found = db.execute('SELECT digest FROM processed WHERE source=? AND turn=?', (source, turn)).fetchone()
            if found and found[0] == signature:
                stats['unchanged'] += 1
                continue
            entry = {'turn': turn, 'signature': signature, 'found': found}
            if not model:
                notes = [(path, excerpt, None) for path, excerpt in matcher.extract(prompt, answer)]
                stats[write_notes(db, matcher, source, entry, notes)] += 1
                continue
            record = semantic_record(number, prompt, answer, context) if paths else None
            if record is None:
                stats[write_notes(db, matcher, source, entry, [], cache_empty=True)] += 1
                continue
            records.append(record)
            entries[number] = entry
        if not records:
            continue
        try:
            if unavailable or not reserve_call(db, daily_limit):
                raise ModelUnavailable()
            result = validate_decisions(request_decisions(model, paths, hints, records), records, paths, SENSITIVE)
        except ModelUnavailable:
            unavailable = True
            stats['deferred'] += len(entries)
            continue
        for number, notes in result.items():
            outcome = write_notes(db, matcher, source, entries[number], notes, cache_empty=True)
            stats[outcome] += 1
    return stats


def tree(db):
    return [dict(row) for row in db.execute("""SELECT notes.path, leaf_preferences.label,
        count(DISTINCT excerpt) AS count, max(notes.rowid) AS revision FROM notes
        JOIN topics ON notes.root=topics.name LEFT JOIN leaf_preferences ON notes.path=leaf_preferences.path
        WHERE topics.enabled=1 GROUP BY notes.path ORDER BY notes.path COLLATE NOCASE""")]


def detail(db, path, offset):
    rows = db.execute("""SELECT excerpt, max(summary) AS summary, min(source) AS source,
        count(DISTINCT source) AS sources, max(recorded) AS recorded FROM notes
        JOIN topics ON notes.root=topics.name WHERE topics.enabled=1 AND path=?
        GROUP BY excerpt ORDER BY recorded DESC, excerpt LIMIT 50 OFFSET ?""", (path, offset))
    result = []
    for row in rows:
        fingerprint = hash_text(row['excerpt'])
        edit = db.execute('SELECT edited_text FROM note_preferences WHERE path=? AND fingerprint=?',
                          (path, fingerprint)).fetchone()
        result.append(dict(row, fingerprint=fingerprint, edited_text=edit[0] if edit else None))
    return result
