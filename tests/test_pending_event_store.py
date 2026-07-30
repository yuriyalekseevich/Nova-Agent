from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from nova_agent.models.calendar import EventDraft, TimeWindow
from nova_agent.models.callback import TOKEN_PATTERN
from nova_agent.services.calendar.state import PendingEventStore

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc)
USER_ID = 42
CHAT_ID = 77


class _Clock:
    """Hand-cranked clock so expiry is tested without sleeping."""

    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _build_draft(summary: str = "Meeting with John") -> EventDraft:
    return EventDraft(
        summary=summary,
        window=TimeWindow(
            start=datetime(2026, 7, 31, 15, 0, tzinfo=KYIV),
            end=datetime(2026, 7, 31, 16, 0, tzinfo=KYIV),
        ),
    )


def _build_store(ttl_seconds: float = 900.0, max_entries: int = 500) -> tuple[PendingEventStore, _Clock]:
    clock = _Clock()
    store = PendingEventStore(ttl_seconds=ttl_seconds, max_entries=max_entries, clock=clock)
    return store, clock


def test_reserve_returns_an_unguessable_token_and_tracks_the_draft() -> None:
    store, _ = _build_store()

    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert TOKEN_PATTERN.match(pending.token)
    assert pending.expires_at == NOW + timedelta(seconds=900)
    assert store.pending_count == 1


def test_reserve_issues_a_distinct_token_per_draft() -> None:
    store, _ = _build_store()

    first = store.reserve(draft=_build_draft("A"), user_id=USER_ID, chat_id=CHAT_ID)
    second = store.reserve(draft=_build_draft("B"), user_id=USER_ID, chat_id=CHAT_ID)

    assert first.token != second.token
    assert store.pending_count == 2


def test_claim_returns_the_draft_to_its_owner() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    claimed = store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID)

    assert claimed is not None
    assert claimed.draft.summary == "Meeting with John"


def test_a_draft_can_only_be_claimed_once() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is not None
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None
    assert store.pending_count == 0


def test_claim_by_another_user_is_refused_and_burns_the_draft() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.claim(token=pending.token, user_id=999, chat_id=CHAT_ID) is None
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_claim_from_another_chat_is_refused() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=999) is None


def test_unknown_token_is_refused() -> None:
    store, _ = _build_store()

    assert store.claim(token="v9BQUbyBsKcuCUvKGan1uQ", user_id=USER_ID, chat_id=CHAT_ID) is None


def test_claim_after_the_ttl_is_refused() -> None:
    store, clock = _build_store(ttl_seconds=60.0)
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    clock.advance(61)

    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_expired_drafts_are_purged_when_new_ones_arrive() -> None:
    store, clock = _build_store(ttl_seconds=60.0)
    store.reserve(draft=_build_draft("Stale"), user_id=USER_ID, chat_id=CHAT_ID)

    clock.advance(120)
    store.reserve(draft=_build_draft("Fresh"), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.pending_count == 1


def test_the_store_stays_within_its_capacity() -> None:
    store, _ = _build_store(max_entries=3)

    tokens = [
        store.reserve(draft=_build_draft(f"Event {index}"), user_id=USER_ID, chat_id=CHAT_ID).token
        for index in range(5)
    ]

    assert store.pending_count == 3
    # The oldest drafts were evicted; the most recent ones survive.
    assert store.claim(token=tokens[0], user_id=USER_ID, chat_id=CHAT_ID) is None
    assert store.claim(token=tokens[-1], user_id=USER_ID, chat_id=CHAT_ID) is not None


def test_discard_forgets_a_draft_and_tolerates_unknown_tokens() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    store.discard(pending.token)
    store.discard(pending.token)

    assert store.pending_count == 0


def test_peek_returns_the_draft_without_consuming_it() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    peeked = store.peek(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID)

    assert peeked is not None
    assert peeked.token == pending.token
    assert store.pending_count == 1


def test_set_alternative_slots_updates_the_pending_draft() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)
    slots = [
        TimeWindow(
            start=datetime(2026, 7, 31, 16, 0, tzinfo=KYIV),
            end=datetime(2026, 7, 31, 17, 0, tzinfo=KYIV),
        )
    ]

    updated = store.set_alternative_slots(
        token=pending.token,
        user_id=USER_ID,
        chat_id=CHAT_ID,
        slots=slots,
    )

    assert updated is not None
    assert updated.alternative_slots == slots
    claimed = store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID)
    assert claimed is not None
    assert claimed.alternative_slots == slots


@pytest.mark.parametrize(
    ("ttl_seconds", "max_entries"),
    [(0.0, 10), (-1.0, 10), (900.0, 0), (900.0, -5)],
)
def test_nonsensical_limits_fail_fast(ttl_seconds: float, max_entries: int) -> None:
    with pytest.raises(ValueError):
        PendingEventStore(ttl_seconds=ttl_seconds, max_entries=max_entries)
