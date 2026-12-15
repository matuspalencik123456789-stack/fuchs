from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import ForeignKey, text
from sqlalchemy.dialects.postgresql import CITEXT, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from adpilot.core.db import Base


class Organization(Base):
    __tablename__ = "organizations"
    __table_args__ = {"schema": "app"}

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(CITEXT)
    name: Mapped[str]
    status: Mapped[str] = mapped_column(server_default=text("'active'"))
    default_timezone: Mapped[str] = mapped_column(server_default=text("'UTC'"))
    default_currency: Mapped[str] = mapped_column(server_default=text("'EUR'"))
    data_region: Mapped[str] = mapped_column(server_default=text("'eu'"))
    settings: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default=text("'{}'::jsonb"))
    # ADR-0020: platform-operator-only (DB trigger, migration 0007); read by the agent runtime.
    is_test_fixture: Mapped[bool] = mapped_column(server_default=text("false"))
    ai_external_processing_approved: Mapped[bool] = mapped_column(server_default=text("false"))
    ai_monthly_spend_limit_micros_usd: Mapped[int | None]  # NULL = environment default (migration 0008)
    row_version: Mapped[int] = mapped_column(server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = {"schema": "app"}

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.organizations.id"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.users.id"))
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.roles.id"))
    status: Mapped[str] = mapped_column(server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))


class Invitation(Base):
    __tablename__ = "invitations"
    __table_args__ = {"schema": "app"}

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    organization_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.organizations.id"))
    email: Mapped[str] = mapped_column(CITEXT)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("app.roles.id"))
    client_grants: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    token_hash: Mapped[bytes]
    expires_at: Mapped[datetime]
    accepted_at: Mapped[datetime | None]
    accepted_by: Mapped[uuid.UUID | None]
    revoked_at: Mapped[datetime | None]
    invited_by: Mapped[uuid.UUID]
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"))
