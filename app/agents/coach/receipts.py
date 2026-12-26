"""Record the changes a chat turn really persisted.

The model can say "đã lưu" without calling a tool. Write tools record a receipt only
after the write succeeds, and the chat handler shows those receipts to the athlete.
"""

from contextvars import ContextVar
from typing import Optional

_RECEIPT_MARK = "💾"
_receipts: ContextVar[Optional[list[str]]] = ContextVar("coach_receipts", default=None)


def start_receipts() -> list[str]:
    """Begin a chat turn. The returned list fills up as tools persist changes."""
    receipts: list[str] = []
    _receipts.set(receipts)
    return receipts


def record_receipt(text: str) -> None:
    receipts = _receipts.get()
    if receipts is not None and text not in receipts:
        receipts.append(text)


def strip_claimed_receipts(reply: str) -> str:
    """Drop a receipt block the model wrote itself by copying earlier messages."""
    return reply.split(_RECEIPT_MARK)[0].rstrip()


def format_receipts(receipts: list[str]) -> str:
    if not receipts:
        return ""
    return f"\n\n{_RECEIPT_MARK} <b>Đã lưu:</b>\n" + "\n".join(
        f"- {r}" for r in receipts
    )
