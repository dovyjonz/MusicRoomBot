# app/services/user_service.py
import logging
from dataclasses import dataclass
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.booking import Booking
from app.models.club import ClubLeader
from app.models.user import User

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class StartUserResult:
    user: User
    created: bool


async def get_user_by_tg_id(db: AsyncSession, tg_user_id: int) -> User | None:
    q = await db.execute(select(User).where(User.tg_user_id == tg_user_id))
    return q.scalar_one_or_none()


async def create_or_update_user(
    db: AsyncSession,
    tg_user_id: int,
    tg_username: str | None,
    full_name: str | None,
    allowed: bool = False,
) -> User:
    tg_username = normalize_username(tg_username)
    u = await get_user_by_tg_id(db, tg_user_id)

    if u:
        # Always update Telegram username if changed
        u.tg_username = tg_username

        # IMPORTANT:
        # Only update full_name if explicitly provided (admin action)
        if full_name is not None:
            u.full_name = full_name

        # Never downgrade allowed flag
        # (Admin may set allowed=True but user should never turn it to False)
        if allowed:
            u.allowed = True

        db.add(u)
        await db.commit()
        await db.refresh(u)
        log.info(
            "User updated",
            extra={
                "user_id": u.id,
                "tg_user_id": tg_user_id,
                "tg_username": tg_username,
                "allowed": u.allowed,
            },
        )
        return u

    # New user created
    user = User()
    user.tg_user_id = tg_user_id
    user.tg_username = tg_username
    user.full_name = full_name
    user.allowed = allowed
    db.add(user)
    await db.commit()
    await db.refresh(user)
    log.info(
        "User created",
        extra={
            "user_id": user.id,
            "tg_user_id": tg_user_id,
            "tg_username": tg_username,
            "allowed": allowed,
        },
    )
    return user


def normalize_username(value: str | None) -> str | None:
    return (value or "").strip().lstrip("@").strip().lower() or None


@dataclass(frozen=True)
class UsernameLookup:
    status: Literal["found", "ambiguous", "not_found"]
    user: User | None = None
    placeholders: tuple[User, ...] = ()


async def find_user_by_username(
    db: AsyncSession, username: str | None
) -> UsernameLookup:
    """Prefer a unique started account, otherwise the newest placeholder."""
    name = normalize_username(username)
    if not name:
        return UsernameLookup("not_found")
    rows = (
        (
            await db.execute(
                select(User)
                .where(func.lower(User.tg_username) == name)
                .order_by(User.id.desc())
            )
        )
        .scalars()
        .all()
    )
    started = [u for u in rows if u.tg_user_id is not None]
    if len(started) > 1:
        return UsernameLookup("ambiguous")
    if not rows:
        return UsernameLookup("not_found")
    return UsernameLookup(
        "found",
        started[0] if started else rows[0],
        tuple(u for u in rows if u.tg_user_id is None),
    )


async def grant_target(
    db: AsyncSession, username: str, full_name: str | None
) -> UsernameLookup:
    """Only consider a name match when corroborated by the username placeholder."""
    lookup = await find_user_by_username(db, username)
    user = lookup.user
    # Do not grant access through a newer duplicate of a banned placeholder.
    for placeholder in lookup.placeholders:
        if placeholder.banned and (
            placeholder.full_name is None
            or placeholder.full_name.casefold() == (full_name or "").casefold()
        ):
            return UsernameLookup("found", placeholder, lookup.placeholders)
    if (
        not user
        or user.banned
        or user.allowed
        or not full_name
        or user.tg_user_id is not None
    ):
        return lookup
    if user.full_name is not None and user.full_name.casefold() != full_name.casefold():
        return lookup
    candidates = (
        (
            await db.execute(
                select(User)
                .where(
                    User.tg_user_id.is_not(None),
                    func.lower(User.full_name) == full_name.lower(),
                )
                .limit(2)
            )
        )
        .scalars()
        .all()
    )
    if len(candidates) == 1:
        return UsernameLookup("found", candidates[0], lookup.placeholders)
    return lookup


async def merge_placeholders(
    db: AsyncSession,
    user: User,
    placeholders: tuple[User, ...],
    *,
    matching_name: str | None = None,
) -> None:
    sources = [
        u
        for u in placeholders
        if u.id != user.id
        and (
            matching_name is None
            or u.full_name is None
            or u.full_name.casefold() == matching_name.casefold()
        )
    ]
    if not sources:
        return
    ids = [u.id for u in sources]
    bookings = await db.scalars(
        select(Booking)
        .where(Booking.user_id.in_(ids))
        .order_by(Booking.id)
        .with_for_update()
    )
    for booking in bookings:
        booking.user_id = user.id
    leaders = (
        (
            await db.execute(
                select(ClubLeader).where(ClubLeader.user_id.in_([user.id, *ids]))
            )
        )
        .scalars()
        .all()
    )
    clubs = {leader.club_id for leader in leaders if leader.user_id == user.id}
    for leader in leaders:
        if leader.user_id == user.id:
            continue
        if leader.club_id in clubs:
            await db.delete(leader)
        else:
            leader.user_id = user.id
            clubs.add(leader.club_id)
    for source in sources:
        user.full_name = user.full_name or source.full_name
        if source.banned and not user.banned:
            user.banned = True
            user.ban_reason = source.ban_reason
            user.banned_until = source.banned_until
            user.ban_count = max(user.ban_count or 0, source.ban_count or 0)
            user.warnings = max(user.warnings or 0, source.warnings or 0)
        user.allowed = not user.banned and (user.allowed or source.allowed)
        await db.delete(source)


async def resolve_start_user(
    db: AsyncSession,
    *,
    tg_user_id: int,
    tg_username: str | None,
    telegram_full_name: str,
) -> StartUserResult:
    """Bind Telegram identity and consolidate grants in one transaction."""
    name = normalize_username(tg_username)
    user = await get_user_by_tg_id(db, tg_user_id)
    placeholders: tuple[User, ...] = ()
    if name:
        placeholders = tuple(
            (
                await db.execute(
                    select(User)
                    .where(
                        User.tg_user_id.is_(None), func.lower(User.tg_username) == name
                    )
                    .order_by(User.id.desc())
                )
            )
            .scalars()
            .all()
        )
    first_start = user is None
    created = first_start and not placeholders
    try:
        if not user:
            user = placeholders[0] if placeholders else User(allowed=False)
        await merge_placeholders(db, user, placeholders)
        user.tg_user_id = tg_user_id
        user.tg_username = name
        user.full_name = user.full_name or telegram_full_name
        if user.banned:
            user.allowed = False
        db.add(user)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        if not first_start:
            raise
        winner = await get_user_by_tg_id(db, tg_user_id)
        if not winner:
            raise
        return StartUserResult(winner, False)
    log.info("Start user resolved", extra={"user_id": user.id})
    return StartUserResult(user, created)


async def list_users(db: AsyncSession) -> list[User]:
    q = await db.execute(
        select(User).order_by(
            func.lower(func.coalesce(User.full_name, "")),
            func.lower(func.coalesce(User.tg_username, "")),
            User.id,
        )
    )
    return list(q.scalars().all())
