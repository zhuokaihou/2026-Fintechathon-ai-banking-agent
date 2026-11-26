"""Owner-scoped NOVA session view assembled from business task views.

Wealth cards live in their own store and are loaded through the wealth card API.
"""

from sqlalchemy.ext.asyncio import AsyncSession

from ...models.nova_task import NovaSessionORM


async def view_session(db: AsyncSession, row: NovaSessionORM) -> dict:
    """Assemble the conversation response without owning business state."""
    # Import projectors here so business modules can call this aggregator.
    from .transfer_manager import transfer_tasks_view
    from .collection_manager import collection_cards
    from .card_subscription_tools import chat_card_operations, chat_subscription_tasks
    from .calendar_tools import chat_calendar_tasks
    from .shop_tools import chat_shop_tasks
    from .scheduled_task_tools import chat_scheduled_tasks
    from .payment_request_tools import chat_payment_request_tasks
    from .task_cards.contact import chat_contact_tasks

    state = row.state or {}
    return {
        "session_id": row.session_id,
        "session_version": row.version,
        "transfer_tasks": await transfer_tasks_view(db, row),
        "collection_cards": await collection_cards(db, row.user_id, row.session_id),
        "card_operations": await chat_card_operations(db, row.user_id, state),
        "subscription_tasks": await chat_subscription_tasks(db, row.user_id, state),
        "calendar_tasks": await chat_calendar_tasks(db, row.user_id, state),
        "shop_tasks": await chat_shop_tasks(db, row.user_id, state, row.session_id),
        "scheduled_tasks": await chat_scheduled_tasks(db, row.user_id, state),
        "payment_request_tasks": await chat_payment_request_tasks(db, row.user_id, state),
        "contact_tasks": await chat_contact_tasks(db, row.user_id, state),
    }


async def get_session(db: AsyncSession, user_id: str, session_id: str) -> dict:
    row = await db.get(NovaSessionORM, session_id)
    if row is None or row.user_id != user_id:
        from .transfer_manager import ManagerError
        raise ManagerError("聊天任务会话不存在", "SESSION_NOT_FOUND", 404)
    return await view_session(db, row)
