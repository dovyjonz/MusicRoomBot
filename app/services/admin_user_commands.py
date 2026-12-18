from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Literal

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.admin import Admin
from app.models.booking import Booking
from app.models.user import User
from app.services.admin_service import add_admin
from app.services.user_service import (
    find_user_by_username,
    grant_target,
    merge_placeholders,
    normalize_username,
)
from app.services.warning_service import (
    BanResult,
    ban_in_tx,
    close_warning_events,
    lock_ban_target,
    notify_ban_effects,
    notify_manual_ban,
)

AMBIGUOUS_USERNAME = "Multiple accounts have this username. Use user search and select the account by ID."
BANNED_ADMIN = "Unban this user before adding them as an admin."
ALREADY_BANNED = "This user is already banned."


class AddAdminResult(Enum):
    USER_BANNED = "user_banned"
    AMBIGUOUS = "ambiguous_username"
    ADDED = "added"
    ALREADY_ADMIN = "already_admin"
    USER_NOT_FOUND = "user_not_found"
    USER_NOT_STARTED = "user_not_started"


AllowOrAddStatus = Literal[
    "ambiguous", "not_found", "created", "updated", "already_allowed", "banned"
]


@dataclass(frozen=True)
class AllowOrAddUserResult:
    status: AllowOrAddStatus
    user: User | None
    did_allow: bool
    did_rename: bool

    @property
    def tg_user_id(self) -> int | None:
        return self.user.tg_user_id if self.user else None


@dataclass(frozen=True)
class RevokeAccessResult:
    user_found: bool
    tg_user_id: int | None = None
    already_revoked: bool = False


@dataclass(frozen=True)
class RevokedBulkUser:
    tg_user_id: int | None
    tg_username: str | None


@dataclass(frozen=True)
class BulkMemberSyncResult:
    updated_revoked: int
    revoked_admins_skipped: int
    revoked_users: list[RevokedBulkUser]
    names_updated: int = 0
    skipped_no_username: int = 0


@dataclass(frozen=True)
class BanUserResult:
    status: Literal["banned", "already_banned", "not_found", "ambiguous"]
    ban_result: BanResult | None = None
    cancelled_bookings: int = 0


class AmbiguousUsernameError(ValueError):
    """A username command cannot choose between multiple started accounts."""


async def _get_user_by_username(db: AsyncSession, username: str) -> User | None:
    lookup = await find_user_by_username(db, username)
    if lookup.status == "ambiguous":
        raise AmbiguousUsernameError("ambiguous_username")
    return lookup.user


async def allow_user(db: AsyncSession, username: str) -> User | None:
    user = await _get_user_by_username(db, username)
    return await allow_user_by_id(db, user.id) if user else None


async def allow_user_by_id(db: AsyncSession, user_id: int) -> User | None:
    """Restore access and clear the ban and warning counter."""
    return await _clear_ban(db, user_id, allow=True)


async def _clear_ban(db: AsyncSession, user_id: int, *, allow: bool) -> User | None:
    await close_warning_events(db, [user_id])
    user = await db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not user:
        return None
    if allow:
        user.allowed = True
    user.warnings = 0
    user.banned = False
    user.ban_reason = None
    user.banned_until = None
    await db.commit()
    return user


async def allow_or_add_user(
    db: AsyncSession,
    *,
    username: str,
    full_name: str | None,
) -> AllowOrAddUserResult:
    name = normalize_username(username)
    if not name:
        return AllowOrAddUserResult("not_found", None, False, False)
    lookup = await grant_target(db, name, full_name)
    if lookup.status == "ambiguous":
        return AllowOrAddUserResult("ambiguous", None, False, False)
    user = lookup.user
    if user:
        if user.banned:
            return AllowOrAddUserResult(
                status="banned",
                user=user,
                did_allow=False,
                did_rename=False,
            )

        did_rename = False
        did_allow = False
        if full_name is not None and full_name != (user.full_name or ""):
            user.full_name = full_name
            did_rename = True
        if not user.allowed:
            user.allowed = True
            did_allow = True

        if not did_allow and not did_rename:
            return AllowOrAddUserResult(
                status="already_allowed",
                user=user,
                did_allow=False,
                did_rename=False,
            )

        user.tg_username = name
        await merge_placeholders(
            db, user, lookup.placeholders, matching_name=full_name or ""
        )

        await db.commit()
        return AllowOrAddUserResult(
            status="updated",
            user=user,
            did_allow=did_allow,
            did_rename=did_rename,
        )

    new_user = User()
    new_user.tg_username = name
    new_user.full_name = full_name
    new_user.allowed = True
    db.add(new_user)
    await db.commit()
    return AllowOrAddUserResult(
        status="created",
        user=new_user,
        did_allow=True,
        did_rename=full_name is not None,
    )


async def unban_user(db: AsyncSession, username: str) -> User | None:
    user = await _get_user_by_username(db, username)
    return await unban_user_by_id(db, user.id) if user else None


async def unban_user_by_id(db: AsyncSession, user_id: int) -> User | None:
    """Clear the ban and warnings without restoring access."""
    return await _clear_ban(db, user_id, allow=False)


async def sync_members_from_csv(
    db: AsyncSession,
    members: Mapping[str, str | None],
) -> BulkMemberSyncResult:
    """
    Revoke users missing from the members CSV and set each listed user's
    display name from it. `members` maps canonical usernames to names.
    """
    members = {name: v for k, v in members.items() if (name := normalize_username(k))}
    skipped_no_username = 0
    admin_ids = set((await db.execute(select(Admin.tg_user_id))).scalars().all())
    existing_users = (await db.execute(select(User))).scalars().all()
    updated_revoked = 0
    revoked_admins_skipped = 0
    revoked_users: list[RevokedBulkUser] = []
    names_updated = 0

    for user in existing_users:
        canon = normalize_username(user.tg_username)
        if not canon:
            if user.allowed and user.tg_user_id not in admin_ids:
                skipped_no_username += 1
            continue
        name = members.get(canon)
        if name and user.full_name != name:
            user.full_name = name
            names_updated += 1
            db.add(user)
        if user.tg_user_id and user.tg_user_id in admin_ids:
            if canon not in members:
                revoked_admins_skipped += 1
            continue
        if canon not in members:
            if user.allowed:
                updated_revoked += 1
                revoked_users.append(
                    RevokedBulkUser(
                        tg_user_id=user.tg_user_id,
                        tg_username=user.tg_username,
                    )
                )
            user.allowed = False
            db.add(user)

    await db.commit()
    return BulkMemberSyncResult(
        updated_revoked=updated_revoked,
        revoked_admins_skipped=revoked_admins_skipped,
        revoked_users=revoked_users,
        names_updated=names_updated,
        skipped_no_username=skipped_no_username,
    )


async def delete_user_by_username(db: AsyncSession, username: str) -> bool:
    user = await _get_user_by_username(db, username)
    return await delete_user_by_id(db, user.id) if user else False


async def delete_user_by_id(db: AsyncSession, user_id: int) -> bool:
    """Delete the account, bookings and admin grant, retaining cancellation history."""
    user = await db.get(User, user_id)
    if not user:
        return False
    bookings = await db.scalars(
        select(Booking)
        .where(Booking.user_id == user_id)
        .order_by(Booking.id)
        .with_for_update()
    )
    for booking in bookings:
        await db.delete(booking)
    await db.flush()
    if user.tg_user_id is not None:
        await db.execute(delete(Admin).where(Admin.tg_user_id == user.tg_user_id))
    await db.delete(user)
    await db.commit()
    return True


async def revoke_user_access(db: AsyncSession, username: str) -> RevokeAccessResult:
    user = await _get_user_by_username(db, username)
    return (
        await revoke_user_access_by_id(db, user.id)
        if user
        else RevokeAccessResult(False)
    )


async def revoke_user_access_by_id(
    db: AsyncSession, user_id: int
) -> RevokeAccessResult:
    """Revoke room access and return the Telegram ID for post-commit removal."""
    user = await db.get(User, user_id, with_for_update=True, populate_existing=True)
    if user is None:
        return RevokeAccessResult(user_found=False)
    if not user.allowed:
        return RevokeAccessResult(
            user_found=True,
            tg_user_id=user.tg_user_id,
            already_revoked=True,
        )

    user.allowed = False
    await db.commit()
    return RevokeAccessResult(user_found=True, tg_user_id=user.tg_user_id)


async def ban_user(
    db: AsyncSession,
    *,
    username: str,
    bot,
    reason: str | None,
) -> BanUserResult:
    lookup = await find_user_by_username(db, username)
    if not lookup.user:
        return BanUserResult(
            "ambiguous" if lookup.status == "ambiguous" else "not_found"
        )
    return await ban_user_by_id(db, lookup.user.id, bot=bot, reason=reason)


async def ban_user_by_id(
    db: AsyncSession, user_id: int, *, bot, reason: str | None = None
) -> BanUserResult:
    """Suspend once, cancel future reservations atomically and notify after commit."""
    target = await lock_ban_target(db, user_id)
    if not target:
        return BanUserResult("not_found")
    user = target.user
    if user.banned:
        return BanUserResult("already_banned")
    slots = [(b.date, b.hour) for b in target.bookings]
    result = await ban_in_tx(db, target, reason)
    await db.commit()
    await notify_ban_effects(bot, user.tg_user_id, slots)
    await notify_manual_ban(bot=bot, user=user, ban_result=result, reason=reason)
    return BanUserResult("banned", result, len(slots))


async def add_admin_by_username(db: AsyncSession, username: str) -> AddAdminResult:
    lookup = await find_user_by_username(db, username)
    if lookup.status == "ambiguous":
        return AddAdminResult.AMBIGUOUS
    return (
        await add_admin_by_id(db, lookup.user.id)
        if lookup.user
        else AddAdminResult.USER_NOT_FOUND
    )


async def add_admin_by_id(db: AsyncSession, user_id: int) -> AddAdminResult:
    """Promote a started, unbanned account."""
    user = await db.get(User, user_id, with_for_update=True, populate_existing=True)
    if not user:
        return AddAdminResult.USER_NOT_FOUND
    if user.banned:
        return AddAdminResult.USER_BANNED
    if user.tg_user_id is None:
        return AddAdminResult.USER_NOT_STARTED

    try:
        await add_admin(db, user.tg_user_id, user.tg_username)
    except IntegrityError:
        await db.rollback()
        return AddAdminResult.ALREADY_ADMIN

    return AddAdminResult.ADDED
