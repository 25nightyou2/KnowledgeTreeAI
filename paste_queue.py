"""Durable background processing for answers submitted by the extension."""
import json
import sqlite3
from contextlib import closing
from threading import Event, Thread

from engine import Matcher, connect, hash_text, index, topics

SCHEMA = """
CREATE TABLE IF NOT EXISTS paste_jobs (
    id TEXT PRIMARY KEY,
    answer TEXT,
    state TEXT NOT NULL,
    result TEXT
);
"""


def process_paste(db, answer, model, daily_limit):
    return index(db, Matcher(topics(db)), 'paste:' + hash_text(answer),
                 [{'id': 'answer', 'prompt': '', 'answer': answer}], model, daily_limit)


class PasteQueue:
    def __init__(self, database, model, daily_limit):
        self.database = database
        self.model = model
        self.daily_limit = daily_limit
        self.wake = Event()
        self.stopped = Event()
        with closing(connect(database)) as db, db:
            db.executescript(SCHEMA)
            db.execute("UPDATE paste_jobs SET state='queued' WHERE state='running'")
        self.thread = Thread(target=self.run, name='paste-queue', daemon=True)
        self.thread.start()

    def close(self):
        self.stopped.set()
        self.wake.set()
        self.thread.join(timeout=1)

    def enqueue(self, db, job_id, answer):
        with db:
            db.execute("INSERT OR IGNORE INTO paste_jobs VALUES (?, ?, 'queued', NULL)", (job_id, answer))
        self.wake.set()
        return self.status(db, job_id)

    @staticmethod
    def status(db, job_id):
        row = db.execute('SELECT state, result FROM paste_jobs WHERE id=?', (job_id,)).fetchone()
        if not row:
            raise LookupError('找不到这次导入任务。')
        return {'job_id': job_id, 'state': row['state'], 'result': json.loads(row['result']) if row['result'] else None}

    def claim(self, db):
        with db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("SELECT id, answer FROM paste_jobs WHERE state='queued' ORDER BY rowid LIMIT 1").fetchone()
            if row:
                db.execute("UPDATE paste_jobs SET state='running' WHERE id=?", (row['id'],))
        return row

    def run(self):
        with closing(connect(self.database)) as db:
            job = None
            while not self.stopped.is_set():
                self.wake.clear()
                try:
                    job = job or self.claim(db)
                    if job:
                        self.process(db, job)
                        job = None
                        continue
                except sqlite3.Error:
                    # The job remains durable if the process or the disk is interrupted.
                    self.stopped.wait(1)
                    continue
                self.wake.wait(1)

    def process(self, db, job):
        try:
            result = process_paste(db, job['answer'], self.model, self.daily_limit)
            state = 'failed' if result['deferred'] or result['failed'] else 'done'
        except Exception:
            state, result = 'failed', None
        with db:
            db.execute('UPDATE paste_jobs SET state=?, answer=NULL, result=? WHERE id=?',
                       (state, json.dumps(result), job['id']))
