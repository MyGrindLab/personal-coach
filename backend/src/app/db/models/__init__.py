"""All ORM models. Importing this package registers every table on `Base.metadata`."""

from app.db.models.coaching import (
    Checkin,
    Message,
    MessageKind,
    MessageRole,
    SafetyEvent,
    SafetySource,
)
from app.db.models.credentials import Credential, CredentialStatus, Provider, SyncState
from app.db.models.jobs import Job, JobKind, JobStatus, SentNotification
from app.db.models.metrics import Activity, ActivitySource, DailyMetric, Physiology
from app.db.models.plans import (
    ExerciseExplanation,
    Goal,
    GoalStatus,
    Plan,
    PlanSession,
    PlanStatus,
    SessionStatus,
)
from app.db.models.profile import (
    ConstraintKind,
    ConstraintSource,
    Document,
    DocumentStatus,
    HealthConstraint,
    Profile,
)
from app.db.models.users import Allowlist, Language, OnboardingState, User

__all__ = [
    "Activity",
    "ActivitySource",
    "Allowlist",
    "Checkin",
    "ConstraintKind",
    "ConstraintSource",
    "Credential",
    "CredentialStatus",
    "DailyMetric",
    "Document",
    "DocumentStatus",
    "ExerciseExplanation",
    "Goal",
    "GoalStatus",
    "HealthConstraint",
    "Job",
    "JobKind",
    "JobStatus",
    "Language",
    "Message",
    "MessageKind",
    "MessageRole",
    "OnboardingState",
    "Physiology",
    "Plan",
    "PlanSession",
    "PlanStatus",
    "Profile",
    "Provider",
    "SafetyEvent",
    "SafetySource",
    "SentNotification",
    "SessionStatus",
    "SyncState",
    "User",
]
