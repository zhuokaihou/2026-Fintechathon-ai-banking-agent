"""Product view cards shown in NOVA chat after the model looked up a wealth product.

Not task cards: each row only records which product a reply viewed, so the chat can
show (and restore) the product detail card under that reply. The card itself reads
current product data from the bank when it is displayed.
"""
from datetime import datetime
from sqlalchemy import DateTime, ForeignKey, Integer, String, func
from sqlalchemy.orm import Mapped, mapped_column
from .base import Base


class NovaWealthViewORM(Base):
    __tablename__ = 'nova_wealth_views'
    view_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    user_id: Mapped[str] = mapped_column(String(32), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey('nova_conversations.conversation_id', ondelete='CASCADE'), index=True)
    request_id: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)
    product_id: Mapped[str] = mapped_column(String(120))
    product_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    name: Mapped[str] = mapped_column(String(200), default='')
    period: Mapped[str] = mapped_column(String(8), default='1y')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
