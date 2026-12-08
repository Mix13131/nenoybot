"""Narrow one-way report-reading policy; no Telegram or storage dependencies."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_OWN_REPORT = re.compile(
    r"\bмо(?:й|его|ему|ем|им)\s+(?:(?:сегодняшн\w*|вчерашн\w*|последн\w*)\s+)?"
    r"отчет(?:а|у|е|ом)?\b")
_OWN_PLURAL = re.compile(r"\bмо(?:и|их|им|ими)\s+отчет(?:ы|ов|ам|ами|ах)\b")
_WEEK = re.compile(r"\bза\s+(?:последние\s+)?(?:неделю|7\s+дней)\b")
_ACTION = re.compile(
    r"\b(?:разбери|разобрать|проанализируй|проанализировать|анализируй|"
    r"оцени|оценить|посмотри|посмотреть|сделай разбор|что скажешь|"
    r"что думаешь|дай обратную связь|сравни|сравнить|подведи итоги)\b")
_NEGATED = re.compile(
    r"\b(?:не\s+(?:надо|нужно|хочу|разбирай|анализируй|оценивай|смотри|делай)|"
    r"отмени|отложи|завтра|позже|другого|других|чуж\w*|коллег\w*|"
    r"недел\w*|месяц\w*|позавчера)\b")
_UNSUPPORTED_DATE = re.compile(r"\b(?:за\s+\d+|\d{1,2}[./-]\d{1,2})")


def report_intent(text: str) -> str | None:
    """Explicit requests for one's own reports, at most seven calendar dates.

    Do not expand an ambiguous follow-up, quoted command, third-party request
    or ordinary discussion into cross-topic retrieval.
    """
    if not isinstance(text, str) or not text.strip():
        return None
    s = ' '.join(text.casefold().replace('ё', 'е').split())
    plural = bool(_OWN_PLURAL.search(s))
    week = bool(_WEEK.search(s))
    remaining = _WEEK.sub('', s)
    if (not (_OWN_REPORT.search(s) or plural) or not _ACTION.search(s)
            or _NEGATED.search(remaining) or _UNSUPPORTED_DATE.search(remaining)
            or re.search(r"\b(?:в этом чате|в этой теме|в текущей теме|в этом сообщении)\b", s)
            or any(c in s for c in ('«', '»', '"', 'http://', 'https://'))):
        return None
    today = bool(re.search(r'\bсегодня(?:шн\w*)?\b|\bза сегодня\b', s))
    yesterday = bool(re.search(r'\bвчера(?:шн\w*)?\b|\bза вчера\b', s))
    if sum((today, yesterday, week)) > 1:
        return None
    return 'today' if today else 'yesterday' if yesterday else 'week' if week or plural else 'latest'


@dataclass(frozen=True)
class ReportWindow:
    since: datetime
    until: datetime
    limit: int
    period: str

    def __post_init__(self):
        if (self.since.tzinfo is None or self.until.tzinfo is None
                or self.since.utcoffset() is None or self.until.utcoffset() is None
                or self.since >= self.until or type(self.limit) is not int
                or not 1 <= self.limit <= 12
                or self.period not in {'today', 'yesterday', 'latest', 'week'}):
            raise ValueError('A bounded timezone-aware report window is required')


@dataclass(frozen=True)
class CrossTopicReportPolicy:
    chat_id: int
    source_topic_id: int
    destination_topic_id: int
    timezone_name: str

    def __post_init__(self):
        if type(self.chat_id) is not int or not -(2**63 - 1) <= self.chat_id < 0:
            raise ValueError('A negative pilot group ID is required')
        if (any(type(v) is not int or not 1 <= v < 2**63
                for v in (self.source_topic_id, self.destination_topic_id))
                or self.source_topic_id == self.destination_topic_id):
            raise ValueError('Two distinct explicit topic IDs are required')
        try:
            if not isinstance(self.timezone_name, str) or not self.timezone_name:
                raise ValueError
            ZoneInfo(self.timezone_name)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError('An explicit IANA group time zone is required') from None

    def applies_to(self, chat: int, topic: int) -> bool:
        return (chat, topic) == (self.chat_id, self.destination_topic_id)

    def is_source_id(self, source_id: str) -> bool:
        # This is only a partitioning hint. Database scope, author, checksum
        # and permission version are independently verified before any use.
        return isinstance(source_id, str) and source_id.startswith(
            f'tgsrc:{self.chat_id}:{self.source_topic_id}:')

    def window(self, period: str, occurred_at: datetime) -> ReportWindow:
        if occurred_at.tzinfo is None or occurred_at.utcoffset() is None:
            raise ValueError('An aware request timestamp is required')
        # Anchor to the actual incoming Telegram request, not worker delay.
        at = occurred_at.astimezone(timezone.utc)
        local = at.astimezone(ZoneInfo(self.timezone_name))
        midnight = local.replace(hour=0, minute=0, second=0, microsecond=0)
        if period == 'today':
            return ReportWindow(midnight.astimezone(timezone.utc),
                                at + timedelta(seconds=1), 12, period)
        if period == 'yesterday':
            return ReportWindow((midnight - timedelta(days=1)).astimezone(timezone.utc),
                                midnight.astimezone(timezone.utc), 12, period)
        if period == 'week':
            return ReportWindow((midnight - timedelta(days=6)).astimezone(timezone.utc),
                                at + timedelta(seconds=1), 12, period)
        if period == 'latest':
            return ReportWindow(at - timedelta(days=7), at + timedelta(seconds=1), 1, period)
        raise ValueError('Unsupported report period')
