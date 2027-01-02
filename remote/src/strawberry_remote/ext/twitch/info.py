"""What the extension tells callers about a channel beyond playing it."""

from strawberry_remote.common.models import Frozen
from strawberry_remote.ext.twitch.models import Panel, Schedule, Segment, User


class Link(Frozen):
    title: str
    url: str


class About(Frozen):
    id: str | None
    login: str
    display_name: str | None
    description: str | None
    followers: int | None
    partner: bool
    affiliate: bool
    links: tuple[Link, ...]
    team: str | None


class ChannelPanel(Frozen):
    id: str | None
    kind: str | None
    title: str | None
    description: str | None
    link: str | None
    image: str | None


class ScheduledStream(Frozen):
    title: str | None
    start: str | None
    end: str | None
    cancelled: bool


def about_of(login: str, user: User) -> About:
    details = user.channel
    team = user.primaryTeam
    roles = user.roles
    return About(
        id=user.id,
        login=login,
        display_name=user.displayName,
        description=user.description,
        followers=user.followers.totalCount if user.followers else None,
        partner=bool(roles and roles.isPartner),
        affiliate=bool(roles and roles.isAffiliate),
        links=tuple(
            Link(title=social.title or social.name or social.url, url=social.url)
            for social in (details.socialMedias if details else [])
            if social.url and (social.title or social.name)
        ),
        team=(team.displayName or team.name) if team else None,
    )


def panel_of(panel: Panel) -> ChannelPanel:
    return ChannelPanel(
        id=panel.id,
        kind=panel.type,
        title=panel.title,
        description=panel.description,
        link=panel.linkURL,
        image=panel.imageURL,
    )


def scheduled(segment: Segment) -> ScheduledStream:
    return ScheduledStream(
        title=segment.title,
        start=segment.startAt,
        end=segment.endAt,
        cancelled=segment.isCancelled,
    )


def schedule_of(schedule: Schedule | None) -> tuple[ScheduledStream, ...]:
    return tuple(scheduled(s) for s in (schedule.segments if schedule else []))
