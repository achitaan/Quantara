"""Versioned storage shared by API and Celery; JSON payloads have typed API schemas."""

from contextlib import contextmanager
from datetime import datetime, timezone
from hashlib import pbkdf2_hmac, sha256
import hmac
import os
import secrets
from threading import RLock
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Column,
    Integer,
    String,
    create_engine,
    delete,
    event,
    inspect,
    select,
    text,
)
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

Base = declarative_base()
# Sessions opened by AUTO_LOGIN, which have no password to prove who asked.
AUTO_SESSIONS_KEPT = 5


class Record(Base):
    __tablename__ = "records"
    id = Column(String(80), primary_key=True)
    kind = Column(String(40), nullable=False, index=True)
    owner = Column(String(100), nullable=False, index=True)
    payload = Column(JSON, nullable=False)
    version = Column(Integer, default=1, nullable=False)
    created_at = Column(
        String(40),
        default=lambda: datetime.now(timezone.utc).isoformat(),
        nullable=False,
    )


class Store:
    def __init__(self, url):
        if url.startswith(("postgresql://", "postgres://")):
            url = "postgresql+psycopg://" + url.split("://", 1)[1]
        self.lock = RLock()
        self.engine = create_engine(
            url,
            connect_args={"check_same_thread": False}
            if url.startswith("sqlite")
            else {},
            pool_pre_ping=True,
            **(
                {"poolclass": StaticPool}
                if url in ("sqlite://", "sqlite:///:memory:")
                else {}
            ),
        )
        if url.startswith("sqlite") and url not in ("sqlite://", "sqlite:///:memory:"):
            # A file database is shared by the API, research workers and the scheduler:
            # WAL lets readers proceed during a write, and busy_timeout waits for a lock
            # instead of failing at once with "database is locked".
            # With live IBKR trading enabled, an acknowledged broker-order write must survive a
            # power loss, so commits are fully synced; otherwise NORMAL is enough under WAL.
            synchronous = (
                "FULL" if os.getenv("IBKR_LIVE_ENABLED", "false").strip().lower() == "true" else "NORMAL"
            )
            self.sqlite_synchronous = synchronous

            @event.listens_for(self.engine, "connect")
            def _sqlite_pragmas(dbapi_connection, _record):
                cursor = dbapi_connection.cursor()
                try:
                    cursor.execute("PRAGMA busy_timeout=5000")
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute(f"PRAGMA synchronous={synchronous}")
                    cursor.execute("PRAGMA foreign_keys=ON")
                finally:
                    cursor.close()

        self.sessions = sessionmaker(self.engine, expire_on_commit=False)
        self.migrate()

    def migrate(self):
        # Append numbered migrations; preserve existing records.
        with self.engine.begin() as conn:
            if self.engine.dialect.name == "postgresql":
                conn.execute(text("SELECT pg_advisory_xact_lock(81736421)"))
            conn.execute(
                text(
                    "CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)"
                )
            )
            if not conn.execute(
                text("SELECT version FROM schema_migrations WHERE version=1")
            ).first():
                Base.metadata.create_all(conn)
                conn.execute(text("INSERT INTO schema_migrations (version) VALUES (1)"))
            if not conn.execute(
                text("SELECT version FROM schema_migrations WHERE version=2")
            ).first():
                columns = {
                    column["name"] for column in inspect(conn).get_columns("records")
                }
                if "created_at" not in columns:
                    conn.execute(
                        text(
                            "ALTER TABLE records ADD COLUMN created_at VARCHAR(40) NOT NULL DEFAULT '1970-01-01T00:00:00+00:00'"
                        )
                    )
                conn.execute(text("INSERT INTO schema_migrations (version) VALUES (2)"))

            if not conn.execute(text("SELECT version FROM schema_migrations WHERE version=3")).first():
                from .timeline import Entry
                Entry.__table__.create(conn, checkfirst=True)
                conn.execute(text("INSERT INTO schema_migrations (version) VALUES (3)"))

    def create_once(self, kind, owner, payload, identifier):
        from .timeline import insert_once
        with self.lock, self.sessions.begin() as session:
            created = insert_once(session, Record, dict(id=identifier, kind=kind, owner=owner,
                                  payload=payload, version=1, created_at=now()), ["id"])
        return self.get(kind, identifier, owner), created

    def create(self, kind, owner, payload, identifier=None):
        identifier = identifier or str(uuid4())
        with self.lock, self.sessions.begin() as session:
            if session.get(Record, identifier):
                raise ValueError("Identifier already exists")
            session.add(Record(id=identifier, kind=kind, owner=owner, payload=payload))
        return {"id": identifier, **payload}

    def get(self, kind, identifier, owner):
        with self.sessions() as session:
            row = session.get(Record, identifier)
            if not row or row.kind != kind or row.owner != owner:
                raise KeyError("Record not found")
            return {"id": row.id, **row.payload}

    def list(self, kind, owner):
        with self.sessions() as session:
            rows = session.scalars(
                select(Record)
                .where(Record.kind == kind, Record.owner == owner)
                .order_by(Record.created_at, Record.id)
            ).all()
            return [{"id": r.id, **r.payload} for r in rows]

    @contextmanager
    def edit(self, kind, identifier, owner, with_session=False):
        # FOR UPDATE provides cross-worker serialization on PostgreSQL.
        with self.lock, self.sessions.begin() as session:
            row = session.scalar(
                select(Record)
                .where(
                    Record.id == identifier, Record.kind == kind, Record.owner == owner
                )
                .with_for_update()
            )
            if not row:
                raise KeyError("Record not found")
            value = dict(row.payload)
            yield (value, session) if with_session else value
            row.payload = value
            row.version += 1

    def delete(self, kind, identifier, owner):
        with self.lock, self.sessions.begin() as session:
            row = session.get(Record, identifier)
            if not row or row.kind != kind or row.owner != owner:
                raise KeyError("Record not found")
            session.delete(row)

    def team_user(self, username, password):
        ident = "user:" + username
        try:
            return self.get("user", ident, "system")
        except KeyError:
            salt = secrets.token_hex(16)
            digest = pbkdf2_hmac(
                "sha256", password.encode(), salt.encode(), 600000
            ).hex()
            return self.create(
                "user",
                "system",
                {"username": username, "salt": salt, "digest": digest},
                ident,
            )

    def login(self, username, password):
        try:
            user = self.get("user", "user:" + username, "system")
        except KeyError:
            # Keep unknown user attempts on the same expensive hashing path.
            user = {"salt": "unknown", "digest": "0" * 64}
        digest = pbkdf2_hmac(
            "sha256", password.encode(), user["salt"].encode(), 600000
        ).hex()
        if not hmac.compare_digest(digest, user["digest"]):
            raise ValueError("Invalid credentials")
        return self.start_session(username)

    def start_session(self, username, auto=False):
        """Open a 24-hour session for an existing account. Callers decide who may ask.

        Expired sessions are removed first. Only a token's hash is stored, so an existing
        session can never be handed out again; `auto` marks sessions opened without a
        password, and only the newest few of those are kept per account.
        """
        self.get("user", "user:" + username, "system")
        token = secrets.token_urlsafe(32)
        stamp = datetime.now(timezone.utc).timestamp()
        with self.lock, self.sessions.begin() as session:
            session.execute(
                delete(Record).where(
                    Record.kind == "session",
                    Record.payload["expires"].as_float() < stamp,
                )
            )
        self.create(
            "session",
            "system",
            {"username": username, "expires": stamp + 86400, "auto": auto},
            "session:" + sha256(token.encode()).hexdigest(),
        )
        if auto:
            with self.lock, self.sessions.begin() as session:
                rows = session.scalars(
                    select(Record)
                    .where(
                        Record.kind == "session",
                        Record.payload["username"].as_string() == username,
                        Record.payload["auto"].as_boolean().is_(True),
                    )
                    .order_by(Record.created_at.desc(), Record.id)
                ).all()
                for old in rows[AUTO_SESSIONS_KEPT:]:
                    session.delete(old)
        return token

    def authenticate(self, token):
        return self.session_info(token)["username"]

    def session_info(self, token):
        """The live session record for a token (`username`, `expires`, `auto`); KeyError when
        missing or expired."""
        if not token:
            raise KeyError("Authentication required")
        value = self.get(
            "session", "session:" + sha256(token.encode()).hexdigest(), "system"
        )
        if value["expires"] < datetime.now(timezone.utc).timestamp():
            raise KeyError("Session expired")
        return value

    def verify_user(self, username, password):
        """True when `password` is the account's current password (PBKDF2, constant time).
        Unknown accounts take the same hashing path and return False."""
        try:
            user = self.get("user", "user:" + str(username), "system")
        except KeyError:
            user = {"salt": "unknown", "digest": "0" * 64}
        digest = pbkdf2_hmac(
            "sha256", str(password or "").encode(), str(user["salt"]).encode(), 600000
        ).hex()
        return hmac.compare_digest(digest, str(user["digest"]))

    def rotate_password(self, username, password):
        """Replace an existing user's password and revoke that user's sessions."""
        salt = secrets.token_hex(16)
        digest = pbkdf2_hmac("sha256", password.encode(), salt.encode(), 600000).hex()
        with self.lock, self.sessions.begin() as session:
            row = session.get(Record, "user:" + username)
            if not row or row.kind != "user":
                raise KeyError("User not found")
            row.payload = {**row.payload, "salt": salt, "digest": digest}
            row.version += 1
            for saved in session.scalars(
                select(Record).where(Record.kind == "session")
            ):
                if saved.payload.get("username") == username:
                    session.delete(saved)

    def seed_user(self, demo):
        username = os.getenv("TEAM_USERNAME", "demo" if demo else "")
        password = os.getenv("TEAM_PASSWORD", "")
        if not username or len(password) < 12:
            raise ValueError(
                "Configure TEAM_USERNAME and TEAM_PASSWORD (at least 12 characters); "
                "run scripts/setup_local.py for local credentials"
            )
        self.team_user(username, password)


def now():
    return datetime.now(timezone.utc).isoformat()
