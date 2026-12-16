import asyncio
from dataclasses import dataclass, field
from secrets import token_urlsafe
from time import monotonic


@dataclass(slots=True)
class CameraSession:
    id: str
    owner: str
    stream_key: str
    expires_at: float
    relay_location: str | None = None
    offer_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class CameraSessionStore:
    def __init__(self, idle_timeout_seconds: int) -> None:
        self.idle_timeout_seconds = idle_timeout_seconds
        self.sessions: dict[str, CameraSession] = {}

    def create(self, owner: str, stream_key: str) -> CameraSession:
        session = CameraSession(token_urlsafe(32), owner, stream_key, monotonic() + self.idle_timeout_seconds)
        self.sessions[session.id] = session
        return session

    def get(self, session_id: str, owner: str) -> CameraSession | None:
        session = self.sessions.get(session_id)
        if session is not None and session.owner == owner and session.expires_at > monotonic():
            return session
        return None

    def touch(self, session: CameraSession, *, minimum_seconds: float = 0) -> None:
        session.expires_at = monotonic() + max(self.idle_timeout_seconds, minimum_seconds)

    def expired(self) -> list[CameraSession]:
        now = monotonic()
        return [session for session in self.sessions.values() if session.expires_at <= now]

    def remove(self, session: CameraSession) -> bool:
        return self.sessions.pop(session.id, None) is not None
