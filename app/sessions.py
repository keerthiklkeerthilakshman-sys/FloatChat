import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass, field

from .database import initialize, insert_rows, dataset_stats


class SessionError(ValueError):
    pass


class WorkspaceError(ValueError):
    """A recoverable selection/capacity conflict, not an expired session."""
    pass


@dataclass
class Session:
    token: str
    touched: float = field(default_factory=time.monotonic)
    lock: threading.RLock = field(default_factory=threading.RLock)
    connection: sqlite3.Connection | None = None
    upload: dict | None = None
    pending_connection: sqlite3.Connection | None = None
    pending: dict | None = None
    choices: dict = field(default_factory=dict)
    discovery_revision: str = ''
    api_key: str = ''
    model: str = ''
    history: dict = field(default_factory=lambda: {'permanent': [], 'upload': []})

    def discard_upload(self):
        if self.connection:
            self.connection.close()
        self.connection = None
        self.upload = None
        self.history['upload'] = []

    def discard_pending(self):
        if self.pending_connection:
            self.pending_connection.close()
        self.pending_connection = None
        self.pending = None


class SessionStore:
    def __init__(self, settings):
        self.settings = settings
        self.items = {}
        self.lock = threading.RLock()

    def create(self):
        self.cleanup()
        with self.lock:
            if len(self.items) >= self.settings.max_sessions:
                raise SessionError('All local sessions are in use. Close an existing session or wait for it to expire.')
            session = Session(token=secrets.token_urlsafe(32))
            self.items[session.token] = session
            return session

    def get(self, token):
        with self.lock:
            session = self.items.get(token)
            if not session or time.monotonic() - session.touched >= self.settings.session_seconds:
                raise SessionError('Your session expired. Reload the page and upload your file again.')
            session.touched = time.monotonic()
            return session

    def install_upload(self, session, parsed, *, staged=False, provenance=None, revision=None):
        with self.lock, session.lock:
            if self.items.get(session.token) is not session:
                raise SessionError('Your session ended while the file was being processed. Reload the page to start again.')
            if revision is not None and revision != session.discovery_revision:
                raise WorkspaceError('The selection changed while downloading. Select your float again.')
            current = sum((s.upload or {}).get('stats', {}).get('observations', 0)
                          + (s.pending or {}).get('stats', {}).get('observations', 0)
                          for s in self.items.values() if s is not session)
            if staged:
                current += (session.upload or {}).get('stats', {}).get('observations', 0)
            if current + len(parsed.rows) > self.settings.max_rows * 2:
                raise WorkspaceError('The temporary data memory budget is full. Remove another upload and try again.')
            conn = sqlite3.connect(':memory:', check_same_thread=False)
            try:
                initialize(conn)
                insert_rows(conn, parsed)
                conn.commit()
                stats = dataset_stats(conn)
                conn.execute('PRAGMA query_only=ON')
            except Exception:
                conn.close()
                raise
            payload = {'id': secrets.token_urlsafe(16), 'filename': parsed.filename,
                       'stats': stats, 'warnings': parsed.warnings, 'provenance': provenance}
            session.discard_pending()
            if staged:
                session.pending_connection, session.pending = conn, payload
            else:
                session.discard_upload()
                session.connection, session.upload = conn, payload
            return payload

    def activate(self, session, ready_id):
        with self.lock, session.lock:
            if self.items.get(session.token) is not session:
                raise SessionError('Your session has ended. Reload the page.')
            if not session.pending or session.pending['id'] != ready_id:
                raise WorkspaceError('This prepared file is no longer available. Select a float again.')
            session.discard_upload()
            session.connection, session.upload = session.pending_connection, session.pending
            session.pending_connection, session.pending = None, None
            return session.upload

    def cleanup(self, all_sessions=False):
        with self.lock:
            for token, session in list(self.items.items()):
                if all_sessions or time.monotonic() - session.touched >= self.settings.session_seconds:
                    if session.lock.acquire(blocking=False):
                        try:
                            session.discard_upload()
                            session.discard_pending()
                            session.choices.clear()
                            session.api_key = ''
                            session.history.clear()
                            del self.items[token]
                        finally:
                            session.lock.release()

    def remove(self, session):
        with self.lock, session.lock:
            session.discard_upload()
            session.discard_pending()
            session.choices.clear()
            session.api_key = ''
            session.history.clear()
            self.items.pop(session.token, None)
