from enum import StrEnum


class Role(StrEnum):
    ANALYST = "analyst"
    REVIEWER = "reviewer"
    READER = "reader"


class RunState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class Verdict(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class InspectionShiftStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class SlipState(StrEnum):
    QUEUED = "queued"
    SEATED = "seated"
    DIALING = "dialing"
    BUMPED = "bumped"
    VERIFIED = "verified"
    UNSEATED = "unseated"


class SlipOutcome(StrEnum):
    CORRECT = "correct"
    WRONG = "wrong"


class UnreachedReason(StrEnum):
    DISCONNECTED = "disconnected"
    NO_ANSWER = "no_answer"
    BUMPED = "bumped"
    UNSEATED = "unseated"


class UrgentState(StrEnum):
    ACTIVE = "active"
    COMPLETED = "completed"
