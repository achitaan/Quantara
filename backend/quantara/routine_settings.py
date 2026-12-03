"""Per-account settings for the companion's proactive routines."""

from datetime import date, datetime, time, timedelta, timezone
from functools import lru_cache
import logging
from typing import Annotated, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, create_model, field_validator, model_validator

from .schemas import Schema
from .timeline import stable_key

log = logging.getLogger(__name__)

HHMM = Annotated[str, Field(pattern=r"^([01]\d|2[0-3]):[0-5]\d$")]
Weekday = Literal[
    "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"
]
WEEKDAYS = (
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
    "saturday",
    "sunday",
)
Level = Literal["quiet", "balanced", "engaged", "custom"]
ROUTINE_IDS = (
    "morning_brief",
    "closing_brief",
    "portfolio_check",
    "cash_flow",
    "weekly_review",
    "follow_up",
    "research_ideas",
)
# Each named level is a set of enabled routines. Price watches have their own switches.
PRESETS = {
    "quiet": {"portfolio_check", "cash_flow"},
    "balanced": {
        "portfolio_check",
        "cash_flow",
        "morning_brief",
        "closing_brief",
        "weekly_review",
        "research_ideas",
    },
    "engaged": set(ROUTINE_IDS),
}


@lru_cache(maxsize=1)
def zone_data_available():
    try:
        ZoneInfo("UTC")
        return True
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False


def zone(name):
    return ZoneInfo(name)


def clock(value: str) -> time:
    return time(int(value[:2]), int(value[3:]))


class QuietHours(Schema):
    enabled: bool = True
    start: HHMM = "22:00"
    end: HHMM = "07:00"

    @model_validator(mode="after")
    def distinct(self):
        if self.start == self.end:
            raise ValueError("Quiet hours must start and end at different times")
        return self


class MorningBrief(Schema):
    enabled: bool = True
    time: HHMM = "08:30"


class ClosingBrief(Schema):
    enabled: bool = True


class PortfolioCheck(Schema):
    enabled: bool = True
    concentration_limit_percent: float = Field(
        default=35, ge=1, le=100, allow_inf_nan=False
    )
    report_changes: bool = True


class CashFlow(Schema):
    enabled: bool = True
    days_ahead: int = Field(default=7, ge=1, le=90)
    starting_balance: float | None = Field(
        default=None,
        ge=-1e12,
        le=1e12,
        allow_inf_nan=False,
        description="The balance before the first recorded cash-flow transaction. Nobody "
        "has entered one until it is set, so shortfalls are not projected while it is "
        "null. 0 means 'not set' too: earlier versions saved 0 for every account, and a "
        "saved 0 cannot be told apart from that default.",
    )

    @field_validator("starting_balance")
    @classmethod
    def zero_means_unset(cls, value):
        return None if value == 0 else value


class WeeklyReview(Schema):
    enabled: bool = True
    weekday: Weekday = "friday"
    time: HHMM = "17:00"


class FollowUp(Schema):
    enabled: bool = False
    after_days: int = Field(default=2, ge=1, le=30)


class ResearchIdeas(Schema):
    enabled: bool = True
    time: HHMM = "12:30"


class RoutineSettings(Schema):
    morning_brief: MorningBrief = Field(default_factory=MorningBrief)
    closing_brief: ClosingBrief = Field(default_factory=ClosingBrief)
    portfolio_check: PortfolioCheck = Field(default_factory=PortfolioCheck)
    cash_flow: CashFlow = Field(default_factory=CashFlow)
    weekly_review: WeeklyReview = Field(default_factory=WeeklyReview)
    follow_up: FollowUp = Field(default_factory=FollowUp)
    research_ideas: ResearchIdeas = Field(default_factory=ResearchIdeas)


def derive_level(routines):
    enabled = {r for r in ROUTINE_IDS if routines[r]["enabled"]}
    return next((n for n, p in PRESETS.items() if p == enabled), "custom")


class CompanionSettings(Schema):
    """How and when the companion reaches out on its own.

    Quiet hours, the time zone, weekdays-only and every routine's time apply to the
    companion's own routines (briefs, portfolio checks, cash-flow notices, reviews and
    follow-ups). A routine that falls due inside quiet hours is delivered at the first
    scheduler tick after they end. Price-watch alerts are market events and carry their
    own observation timestamps: they are never delayed, filtered or re-timed by these
    settings, only by each watch's own switch.

    `proactivity` is always derived from the routines' enabled flags: a named level
    means exactly that preset is on; any other combination reads `custom`.
    """

    proactivity: Level = "balanced"
    tone: Literal["brief", "detailed"] = "brief"
    timezone: str = Field(
        default="America/Toronto",
        max_length=64,
        description="IANA time zone name, for example America/Toronto.",
    )
    quiet_hours: QuietHours = Field(
        default_factory=QuietHours,
        description="Window in the account's time zone, which may wrap past midnight. "
        "It does not apply to price-watch alerts.",
    )
    weekdays_only: bool = False
    show_reasoning: bool = Field(
        default=True,
        description="Ask the local model to think before it answers and keep its reasoning "
        "with each reply. Off means no thinking is requested, which also saves time. "
        "The server-wide LLM_THINK=false switch overrides this.",
    )
    routines: RoutineSettings = Field(default_factory=RoutineSettings)

    @field_validator("timezone")
    @classmethod
    def known_zone(cls, value):
        if not zone_data_available():
            raise ValueError(
                "Time zone data is not installed on the server (install the tzdata package)"
            )
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError(
                f"Unknown time zone '{value}'. Use an IANA name such as America/Toronto"
            ) from None
        return value

    @model_validator(mode="after")
    def consistent(self):
        weekly = self.routines.weekly_review
        if self.weekdays_only and weekly.weekday in ("saturday", "sunday"):
            raise ValueError(
                "The weekly review is set for a weekend, which weekdays_only excludes. "
                "Choose a weekday for the review or turn weekdays_only off"
            )
        return self


def partial(model, name):
    """A copy of `model` whose fields are all optional; unset fields are left unchanged."""
    fields = {
        key: (
            Annotated[info.annotation, *info.metadata]
            if info.metadata
            else info.annotation,
            Field(default=None),
        )
        for key, info in model.model_fields.items()
    }
    return create_model(name, __base__=Schema, **fields)


QuietHoursUpdate = partial(QuietHours, "QuietHoursUpdate")
_ROUTINE_UPDATES = {
    "morning_brief": partial(MorningBrief, "MorningBriefUpdate"),
    "closing_brief": partial(ClosingBrief, "ClosingBriefUpdate"),
    "portfolio_check": partial(PortfolioCheck, "PortfolioCheckUpdate"),
    "cash_flow": partial(CashFlow, "CashFlowUpdate"),
    "weekly_review": partial(WeeklyReview, "WeeklyReviewUpdate"),
    "follow_up": partial(FollowUp, "FollowUpUpdate"),
    "research_ideas": partial(ResearchIdeas, "ResearchIdeasUpdate"),
}


class _RoutinesUpdate(Schema):
    @model_validator(mode="before")
    @classmethod
    def known(cls, data):
        if isinstance(data, dict):
            unknown = [k for k in data if k not in ROUTINE_IDS]
            if unknown:
                raise ValueError(
                    f"Unknown routine '{unknown[0]}'. Known routines: "
                    + ", ".join(ROUTINE_IDS)
                )
        return data


RoutineSettingsUpdate = create_model(
    "RoutineSettingsUpdate",
    __base__=_RoutinesUpdate,
    **{key: (model, None) for key, model in _ROUTINE_UPDATES.items()},
)


class CompanionSettingsUpdate(Schema):
    """Partial update. Omitted fields keep their saved value.

    Sending a named `proactivity` first applies that preset's enabled flags, then any
    explicit routine toggles in the same request. `custom` leaves the flags unchanged.
    """

    proactivity: Level = Field(default=None)
    tone: Literal["brief", "detailed"] = Field(default=None)
    timezone: str = Field(default=None, max_length=64)
    quiet_hours: QuietHoursUpdate = Field(default=None)
    weekdays_only: bool = Field(default=None)
    show_reasoning: bool = Field(default=None)
    routines: RoutineSettingsUpdate = Field(default=None)


def merge(base, patch):
    out = dict(base)
    for key, value in patch.items():
        out[key] = merge(base[key], value) if isinstance(value, dict) else value
    return out


def settings_key(owner):
    return stable_key(owner, "companion-settings")


def read(saved):
    """Settings from a saved payload; defaults when it cannot be read.

    A payload saved before a routine existed has no entry for it. That routine takes its
    default, except that an account on a named level keeps meaning exactly that level."""
    try:
        value = {k: v for k, v in saved.items() if k != "id"}
        routines = value.get("routines")
        if isinstance(routines, dict) and "research_ideas" not in routines:
            level = value.get("proactivity")
            if level in PRESETS:
                routines = {
                    **routines,
                    "research_ideas": {"enabled": "research_ideas" in PRESETS[level]},
                }
                value = {**value, "routines": routines}
        return CompanionSettings.model_validate(value)
    except ValueError:
        log.warning("Saved companion settings are invalid; using defaults")
        return CompanionSettings()


def load(store, owner):
    try:
        saved = store.get("companion_settings", settings_key(owner), owner)
    except KeyError:
        return CompanionSettings()
    return read(saved)


def update(store, owner, patch):
    """Apply a partial update and return the saved settings.

    The saved settings are read, merged and written inside one edit lock, so two saves
    that change different fields cannot overwrite each other.
    """
    patch = dict(patch)
    level = patch.pop("proactivity", None)
    ident = settings_key(owner)
    store.create_once(
        "companion_settings",
        owner,
        CompanionSettings().model_dump(mode="json"),
        ident,
    )
    with store.edit("companion_settings", ident, owner) as saved:
        current = read(saved).model_dump(mode="json")
        if level in PRESETS:
            for routine in ROUTINE_IDS:
                current["routines"][routine]["enabled"] = routine in PRESETS[level]
        merged = merge(current, patch)
        merged["proactivity"] = derive_level(merged["routines"])
        value = CompanionSettings.model_validate(merged).model_dump(mode="json")
        saved.clear()
        saved.update(value)
    return CompanionSettings.model_validate(value)


# --- local-time helpers -------------------------------------------------------


def at_local(day: date, wall: time, tz) -> datetime:
    """A local wall-clock moment as UTC.

    A time inside a spring-forward gap lands just after the gap, and a repeated
    autumn hour resolves to its first occurrence, so every local date has one moment.
    """
    return datetime.combine(day, wall, tzinfo=tz).astimezone(timezone.utc)


def in_quiet(quiet, local: datetime) -> bool:
    if not quiet.enabled:
        return False
    now = local.time().replace(second=0, microsecond=0)
    start, end = clock(quiet.start), clock(quiet.end)
    return start <= now < end if start < end else now >= start or now < end


def quiet_end_after(quiet, moment: datetime, tz) -> datetime:
    """The end of the quiet window containing `moment`, or `moment` itself."""
    local = moment.astimezone(tz)
    if not in_quiet(quiet, local):
        return moment
    start, end = clock(quiet.start), clock(quiet.end)
    day = local.date()
    if start >= end and local.time() >= start:
        day += timedelta(days=1)
    return at_local(day, end, tz)
