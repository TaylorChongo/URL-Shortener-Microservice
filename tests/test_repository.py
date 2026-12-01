from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Event, Lock
from time import monotonic, sleep
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.models import Tag, URL, User
from app.repositories import TagRepository, URLRepository, UserRepository
from app.services import TierLimitError, UrlShortenerService


def create_user(session: Session) -> int:
    user = User(email=f"{uuid4().hex}@example.test", hashed_password="test")
    session.add(user)
    session.commit()
    return user.id


def create_url(
    session: Session,
    user_id: int,
    code: str,
    click_count: int = 0,
    expires_at=None,
    is_active: bool = True,
) -> URL:
    url = URL(
        user_id=user_id,
        short_code=code,
        original_url=f"https://example.test/{code}",
        click_count=click_count,
        expires_at=expires_at,
        is_active=is_active,
    )
    session.add(url)
    session.commit()
    return url


def wait_for_lock(engine, pid: int) -> None:
    deadline = monotonic() + 5
    with engine.connect() as observer:
        while monotonic() < deadline:
            wait_type = observer.execute(
                text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                {"pid": pid},
            ).scalar_one_or_none()
            if wait_type == "Lock":
                return
            sleep(0.02)
    raise AssertionError(f"PostgreSQL backend {pid} did not wait for a lock")


def test_archive_expired_urls_stamps_only_expired_links_once(postgres_engine):
    yesterday = datetime.now(timezone.utc) - timedelta(days=1)
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)

    with Session(postgres_engine) as session:
        user_id = create_user(session)
        expired = create_url(session, user_id, "gone1", expires_at=yesterday)
        never_expires = create_url(session, user_id, "live1")
        expires_soon = create_url(session, user_id, "soon1", expires_at=tomorrow)

        urls = URLRepository(session)
        assert urls.archive_expired_urls() == 1  # only the expired link

        session.expire_all()
        assert session.get(URL, expired.id).archived_at is not None
        assert session.get(URL, never_expires.id).archived_at is None
        assert session.get(URL, expires_soon.id).archived_at is None

        # a second run must not stamp anything again (archived_at stays set once)
        first_stamp = session.get(URL, expired.id).archived_at
        assert urls.archive_expired_urls() == 0
        assert session.get(URL, expired.id).archived_at == first_stamp


def test_repository_filters_links_and_orders_popular(postgres_engine):
    with Session(postgres_engine) as session:
        user_id = create_user(session)
        active = create_url(session, user_id, "active1", click_count=3)
        expired = create_url(
            session,
            user_id,
            "expired1",
            click_count=1,
            expires_at=datetime.now(timezone.utc) - timedelta(minutes=1),
        )
        popular = create_url(session, user_id, "popular1", click_count=20)

        urls = URLRepository(session)

        assert urls.active_urls(active.short_code).id == active.id
        assert urls.active_urls(expired.short_code) is None
        assert urls.expired_urls(expired.short_code).id == expired.id
        assert [row.short_code for row in urls.popular_urls(user_id, limit=2)] == [
            popular.short_code,
            active.short_code,
        ]


def test_tag_creation_is_safe_when_a_concurrent_insert_exists(postgres_engine):
    with Session(postgres_engine) as session:
        user_id = create_user(session)

    first_session = Session(postgres_engine)
    first_tags = TagRepository(first_session).get_or_create(["shared-tag"])
    first_session.flush()
    first_tag_id = first_tags[0].id

    worker_started = Event()
    worker_returned = Event()
    worker_pid = []

    def create_second_link():
        with Session(postgres_engine) as session:
            worker_pid.append(session.scalar(text("SELECT pg_backend_pid()")))
            worker_started.set()
            tags = TagRepository(session).get_or_create(["shared-tag"])
            worker_returned.set()
            URLRepository(session).create(
                user_id=user_id,
                short_code="second1",
                original_url="https://example.test/second1",
                tags=tags,
                details={},
            )
            return tags[0].id

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(create_second_link)
        try:
            assert worker_started.wait(timeout=5)
            wait_for_lock(postgres_engine, worker_pid[0])
            URLRepository(first_session).create(
                user_id=user_id,
                short_code="first01",
                original_url="https://example.test/first01",
                tags=first_tags,
                details={},
            )
        except Exception:
            first_session.rollback()
            if worker_returned.is_set():
                future.result(timeout=5)
            raise
        finally:
            first_session.close()

        assert future.result(timeout=5) == first_tag_id

    with Session(postgres_engine) as session:
        assert session.scalar(select(func.count(Tag.id)).where(Tag.name == "shared-tag")) == 1
        assert session.scalar(select(func.count(URL.id))) == 2


def test_concurrent_free_link_creation_respects_active_link_limit(postgres_engine):
    with Session(postgres_engine) as session:
        user_id = create_user(session)
        for index in range(9):
            create_url(session, user_id, f"existing{index}")

    blocker = Session(postgres_engine)
    blocker_user = blocker.get(User, user_id)
    assert blocker_user is not None
    UserRepository(blocker).lock_for_update(blocker_user)

    ready = Barrier(3)
    worker_pids = []
    worker_pids_lock = Lock()

    def add_link(index: int) -> str:
        with Session(postgres_engine) as session:
            user = session.get(User, user_id)
            assert user is not None
            pid = session.scalar(text("SELECT pg_backend_pid()"))
            with worker_pids_lock:
                worker_pids.append(pid)
            ready.wait(timeout=5)
            service = UrlShortenerService(
                URLRepository(session),
                TagRepository(session),
                UserRepository(session),
            )
            try:
                service.shorten(
                    user=user,
                    original_url=f"https://example.test/concurrent{index}",
                    tag_names=[],
                    details={},
                )
            except TierLimitError:
                return "limit"
            return "created"

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(add_link, index) for index in range(2)]
        ready.wait(timeout=5)
        try:
            for pid in worker_pids:
                wait_for_lock(postgres_engine, pid)
        finally:
            blocker.commit()
            blocker.close()

        assert sorted(future.result(timeout=5) for future in futures) == ["created", "limit"]

    with Session(postgres_engine) as session:
        assert session.scalar(select(func.count(URL.id))) == 10


def test_link_update_waits_for_row_lock(postgres_engine):
    with Session(postgres_engine) as session:
        user_id = create_user(session)
        url = create_url(session, user_id, "locked1")
        code = url.short_code
        url_id = url.id

    first_session = Session(postgres_engine)
    first_url = URLRepository(first_session).get_for_user(user_id, code, for_update=True)
    first_url_id = first_url.id
    worker_started = Event()
    worker_pid = []

    def get_locked_link():
        with Session(postgres_engine) as session:
            worker_pid.append(session.scalar(text("SELECT pg_backend_pid()")))
            worker_started.set()
            locked_url = URLRepository(session).get_for_user(user_id, code, for_update=True)
            session.commit()
            return locked_url.id

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(get_locked_link)
        try:
            assert worker_started.wait(timeout=5)
            wait_for_lock(postgres_engine, worker_pid[0])
            first_session.commit()
        except Exception:
            first_session.rollback()
            raise
        finally:
            first_session.close()

        assert future.result(timeout=5) == url_id == first_url_id
