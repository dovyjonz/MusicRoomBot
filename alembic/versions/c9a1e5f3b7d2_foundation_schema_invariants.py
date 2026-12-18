"""foundation schema invariants

Revision ID: c9a1e5f3b7d2
Revises: a3f9c1e7b2d4
Create Date: 2026-12-18 00:00:00.000000

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "c9a1e5f3b7d2"
down_revision: str | Sequence[str] | None = "a3f9c1e7b2d4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # club_leaders.club_id is required; remove legacy orphan rows first.
    op.execute(sa.text("DELETE FROM club_leaders WHERE club_id IS NULL"))
    op.alter_column(
        "club_leaders",
        "club_id",
        existing_type=sa.Integer(),
        nullable=False,
    )

    # Keep cancellation history when a user is deleted.
    op.drop_constraint(
        "club_slot_cancellations_cancelled_by_user_id_fkey",
        "club_slot_cancellations",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "club_slot_cancellations_cancelled_by_user_id_fkey",
        "club_slot_cancellations",
        "users",
        ["cancelled_by_user_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.alter_column(
        "club_slot_cancellations",
        "cancelled_by_user_id",
        existing_type=sa.Integer(),
        nullable=True,
    )

    # Replace duplicate unique constraint + non-unique index with one unique
    # index plus a case-insensitive unique index on lower(name).
    op.drop_constraint("clubs_name_key", "clubs", type_="unique")
    op.drop_index("ix_clubs_name", table_name="clubs")
    op.create_index("ix_clubs_name", "clubs", ["name"], unique=True)
    op.create_index(
        "uq_clubs_name_lower",
        "clubs",
        [sa.text("lower(name)")],
        unique=True,
    )

    # Cancel pre-existing duplicate pending offers, keeping the newest id.
    op.execute(
        sa.text(
            """
            UPDATE gift_offers
            SET status = 'cancelled'
            WHERE status = 'pending'
              AND id NOT IN (
                  SELECT MAX(id)
                  FROM gift_offers
                  WHERE status = 'pending'
                  GROUP BY booking_id
              )
            """
        )
    )
    op.create_index(
        "uq_gift_offers_pending_booking",
        "gift_offers",
        ["booking_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.execute(
        sa.text(
            """
            UPDATE swap_offers
            SET status = 'cancelled'
            WHERE status = 'pending'
              AND id NOT IN (
                  SELECT MAX(id)
                  FROM swap_offers
                  WHERE status = 'pending'
                  GROUP BY (
                      giver_user_id,
                      receiver_user_id,
                      give_date,
                      give_hour,
                      want_date,
                      want_hour
                  )
              )
            """
        )
    )
    op.create_index(
        "uq_swap_offers_pending_pair",
        "swap_offers",
        [
            "giver_user_id",
            "receiver_user_id",
            "give_date",
            "give_hour",
            "want_date",
            "want_hour",
        ],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "warning_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Integer(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "triggered_auto_ban",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("FALSE"),
        ),
        sa.Column("reverted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )
    op.create_index(
        "ix_warning_events_user_id",
        "warning_events",
        ["user_id"],
        unique=False,
    )


def downgrade() -> None:
    bind = op.get_bind()
    null_count = bind.execute(
        sa.text(
            "SELECT COUNT(*) FROM club_slot_cancellations "
            "WHERE cancelled_by_user_id IS NULL"
        )
    ).scalar_one()
    if null_count:
        raise RuntimeError(
            "Cannot downgrade foundation schema invariants: "
            f"{null_count} club_slot_cancellations row(s) have "
            "cancelled_by_user_id IS NULL, which the previous schema does not allow"
        )

    op.drop_index("ix_warning_events_user_id", table_name="warning_events")
    op.drop_table("warning_events")

    op.drop_index("uq_swap_offers_pending_pair", table_name="swap_offers")
    op.drop_index("uq_gift_offers_pending_booking", table_name="gift_offers")

    op.drop_index("uq_clubs_name_lower", table_name="clubs")
    op.drop_index("ix_clubs_name", table_name="clubs")
    op.create_index("ix_clubs_name", "clubs", ["name"], unique=False)
    op.create_unique_constraint("clubs_name_key", "clubs", ["name"])

    op.drop_constraint(
        "club_slot_cancellations_cancelled_by_user_id_fkey",
        "club_slot_cancellations",
        type_="foreignkey",
    )
    op.create_foreign_key(
        "club_slot_cancellations_cancelled_by_user_id_fkey",
        "club_slot_cancellations",
        "users",
        ["cancelled_by_user_id"],
        ["id"],
    )
    op.alter_column(
        "club_slot_cancellations",
        "cancelled_by_user_id",
        existing_type=sa.Integer(),
        nullable=False,
    )

    op.alter_column(
        "club_leaders",
        "club_id",
        existing_type=sa.Integer(),
        nullable=True,
    )
