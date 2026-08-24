from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from nova_agent.models.callback import TOKEN_PATTERN
from nova_agent.models.capture import CaptureDraft
from nova_agent.services.capture.state import PendingCaptureStore

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 30, 12, 0, tzinfo=timezone.utc)
USER_ID = 42
CHAT_ID = 77


class _Clock:
    def __init__(self, now: datetime = NOW) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now = self.now + timedelta(seconds=seconds)


def _build_draft(summary: str = "Ann's Birthday") -> CaptureDraft:
    return CaptureDraft(
        summary=summary,
        extracted_date=datetime(2027, 1, 31, tzinfo=KYIV),
        confirmation_text=f"Save this: '{summary}'?",
    )


def _build_store(
    ttl_seconds: float = 900.0, max_entries: int = 500
) -> tuple[PendingCaptureStore, _Clock]:
    clock = _Clock()
    store = PendingCaptureStore(ttl_seconds=ttl_seconds, max_entries=max_entries, clock=clock)
    return store, clock


def test_find_active_returns_latest_pending_for_chat() -> None:
    store, _ = _build_store()
    first = store.reserve(draft=_build_draft("First"), user_id=USER_ID, chat_id=CHAT_ID)
    second = store.reserve(draft=_build_draft("Second"), user_id=USER_ID, chat_id=CHAT_ID)

    active = store.find_active(user_id=USER_ID, chat_id=CHAT_ID)

    assert active is not None
    assert active.token == second.token
    assert active.draft.summary == "Second"
    assert store.peek(token=first.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_reserve_returns_an_unguessable_token_and_tracks_the_draft() -> None:
    store, _ = _build_store()

    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert TOKEN_PATTERN.match(pending.token)
    assert pending.expires_at == NOW + timedelta(seconds=900)
    assert store.pending_count == 1


def test_reserve_replaces_previous_pending_for_same_chat() -> None:
    store, _ = _build_store()
    first = store.reserve(draft=_build_draft("First"), user_id=USER_ID, chat_id=CHAT_ID)
    second = store.reserve(draft=_build_draft("Second"), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.pending_count == 1
    assert store.find_active(user_id=USER_ID, chat_id=CHAT_ID) is not None
    assert store.find_active(user_id=USER_ID, chat_id=CHAT_ID).token == second.token
    assert store.peek(token=first.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_claim_returns_the_draft_to_its_owner() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    claimed = store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID)

    assert claimed is not None
    assert claimed.draft.summary == "Ann's Birthday"
    assert store.pending_count == 0


def test_a_draft_can_only_be_claimed_once() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is not None
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_claim_by_another_user_is_refused_and_burns_the_draft() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    assert store.claim(token=pending.token, user_id=999, chat_id=CHAT_ID) is None
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None


def test_peek_keeps_the_token_claimable() -> None:
    store, _ = _build_store()
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    peeked = store.peek(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID)

    assert peeked is not None
    assert peeked.draft.summary == "Ann's Birthday"
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is not None


def test_expired_draft_cannot_be_peeked_or_claimed() -> None:
    store, clock = _build_store(ttl_seconds=60)
    pending = store.reserve(draft=_build_draft(), user_id=USER_ID, chat_id=CHAT_ID)

    clock.advance(61)

    assert store.peek(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None
    assert store.claim(token=pending.token, user_id=USER_ID, chat_id=CHAT_ID) is None


@pytest.mark.parametrize("ttl_seconds,max_entries", [(0, 10), (-1, 10), (10, 0), (10, -1)])
def test_store_rejects_non_positive_limits(ttl_seconds: float, max_entries: int) -> None:
    with pytest.raises(ValueError):
        PendingCaptureStore(ttl_seconds=ttl_seconds, max_entries=max_entries)
