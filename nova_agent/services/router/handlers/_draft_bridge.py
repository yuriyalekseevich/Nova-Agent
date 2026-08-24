"""Shared helpers for domain content handlers."""

from nova_agent.config.constants import CAPTURE_CONFIRMATION_MAX_LENGTH, CAPTURE_SUMMARY_MAX_LENGTH
from nova_agent.models.capture import CaptureCategory, CaptureDraft, NotionCategory
from nova_agent.models.domain import IdeaDraft, QuickNoteDraft, SpendDraft


def spend_draft_to_capture(draft: SpendDraft) -> CaptureDraft:
    summary = draft.summary
    if draft.place and draft.amount is not None:
        currency = draft.currency or "EUR"
        summary = f"{draft.amount:g} {currency} @ {draft.place}"
    return CaptureDraft(
        summary=summary[:CAPTURE_SUMMARY_MAX_LENGTH],
        extracted_date=draft.spend_date,
        suggested_category=CaptureCategory.NOTE,
        notion_category=NotionCategory.SPENDS,
        confirmation_text=summary[:CAPTURE_CONFIRMATION_MAX_LENGTH],
        amount=draft.amount,
        currency=draft.currency,
        place=draft.place,
        expense_type=draft.expense_type,
        note=draft.note,
    )


def idea_draft_to_capture(draft: IdeaDraft) -> CaptureDraft:
    title = draft.title
    if draft.tags:
        tag_suffix = " · ".join(draft.tags)
        title = f"{title} ({tag_suffix})"
    if draft.body:
        title = f"{title}: {draft.body}"[:CAPTURE_SUMMARY_MAX_LENGTH]
    return CaptureDraft(
        summary=title[:CAPTURE_SUMMARY_MAX_LENGTH],
        suggested_category=CaptureCategory.NOTE,
        notion_category=NotionCategory.IDEA,
        confirmation_text=title[:CAPTURE_CONFIRMATION_MAX_LENGTH],
    )


def quick_note_draft_to_capture(draft: QuickNoteDraft) -> CaptureDraft:
    summary = draft.title
    if draft.body:
        summary = f"{draft.title}: {draft.body}"[:CAPTURE_SUMMARY_MAX_LENGTH]
    return CaptureDraft(
        summary=summary[:CAPTURE_SUMMARY_MAX_LENGTH],
        suggested_category=CaptureCategory.NOTE,
        notion_category=NotionCategory.DEFAULT,
        confirmation_text=summary[:CAPTURE_CONFIRMATION_MAX_LENGTH],
    )
