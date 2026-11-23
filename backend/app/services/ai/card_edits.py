"""本人直接在任务卡上的修改记录。

本人改卡（字段改完即写回）不经过对话，模型下一轮若不读卡就不知道卡已变。这里在每次本人改卡、
取消卡后，按统一卡片视图比对改动前后的字段与勾选项，存入会话的任务流状态；下一轮对话把
“自上一轮以来本人在卡上改了什么”作为一条系统消息放进模型上下文，处理完这一轮后清除。
只记录卡片视图里本人本来就看得到的内容（号码只有尾号），不记录验证码或完整号码。
"""
import logging
from datetime import datetime, timezone

from ..bank import nova_conversations as chats
from . import task_flow

logger = logging.getLogger(__name__)

KEY = "user_card_edits"
MAX_EDITS = 40
_SKIP_FIELDS = {"version"}


def _selected(card: dict) -> dict[str, list[str]]:
    result = {}
    for name, items in (card.get("options") or {}).items():
        if isinstance(items, list) and any(isinstance(item, dict) and "selected" in item for item in items):
            result[name] = [str(item.get("label") or item.get("option_id")) for item in items
                            if isinstance(item, dict) and item.get("selected")]
    return result


def diff(before: dict | None, after: dict | None) -> list[dict]:
    """两份统一卡片视图之间，本人看得到的字段、状态与勾选项的变化。"""
    before, after = before or {}, after or {}
    changes = []
    old_fields, new_fields = before.get("fields") or {}, after.get("fields") or {}
    for key in sorted(set(old_fields) | set(new_fields)):
        if key not in _SKIP_FIELDS and old_fields.get(key) != new_fields.get(key):
            changes.append({"field": key, "before": old_fields.get(key), "after": new_fields.get(key)})
    if before.get("status") != after.get("status"):
        changes.append({"field": "status", "before": before.get("status"), "after": after.get("status")})
    old_selected, new_selected = _selected(before), _selected(after)
    for key in sorted(set(old_selected) | set(new_selected)):
        if old_selected.get(key, []) != new_selected.get(key, []):
            changes.append({"field": f"options.{key}（已勾选）", "before": old_selected.get(key, []),
                            "after": new_selected.get(key, [])})
    return changes


async def record(ctx, card_type: str, card_id: str, before: dict | None, after: dict | None,
                 action: str = "change") -> None:
    """合并记录一次本人改卡：同一张卡同一字段保留最早的原值与最新的现值；改回原值则不再提示。"""
    changes = diff(before, after)
    if not changes:
        return
    for _ in range(3):
        try:
            row, data = await task_flow.load(ctx)
            edits = [item for item in data.get(KEY, []) if isinstance(item, dict)]
            entry = next((item for item in edits if item.get("card_id") == card_id), None)
            if entry is None:
                entry = {"card_type": card_type, "card_id": card_id, "changes": []}
                edits.append(entry)
            merged = {item["field"]: item for item in entry["changes"]}
            for change in changes:
                previous = merged.get(change["field"])
                merged[change["field"]] = {**change, "before": previous["before"]} if previous else change
            entry["changes"] = [item for item in merged.values() if item["before"] != item["after"]]
            entry["action"] = "cancel" if action == "cancel" else entry.get("action", "change")
            entry["at"] = datetime.now(timezone.utc).isoformat()
            data[KEY] = [item for item in edits if item.get("changes")][-MAX_EDITS:]
            await task_flow.save(ctx, row, data)
            return
        except chats.ConversationError as error:
            await ctx.db.rollback()
            if getattr(error, "status_code", None) != 409:
                break
        except Exception:
            await ctx.db.rollback()
            break
    logger.warning("本人改卡记录未能保存：card_type=%s", card_type)


async def pending(ctx) -> list[dict]:
    try:
        _, data = await task_flow.load(ctx)
    except Exception:
        return []
    return [item for item in data.get(KEY, []) if isinstance(item, dict) and item.get("changes")]


async def consume(ctx, seen: list[dict]) -> None:
    """清除本轮已放进上下文的记录；本轮期间新增或再次修改的记录保留到下一轮。"""
    if not seen:
        return
    stamps = {(item.get("card_id"), item.get("at")) for item in seen}
    for _ in range(3):
        try:
            row, data = await task_flow.load(ctx)
            remaining = [item for item in data.get(KEY, [])
                         if (item.get("card_id"), item.get("at")) not in stamps]
            if len(remaining) == len(data.get(KEY, [])):
                return
            data[KEY] = remaining
            await task_flow.save(ctx, row, data)
            return
        except chats.ConversationError as error:
            await ctx.db.rollback()
            if getattr(error, "status_code", None) != 409:
                return
        except Exception:
            await ctx.db.rollback()
            return


def _shown(field: str, value):
    """以分为单位的金额同时给出元，与卡片上本人看到的写法一致。"""
    if field.endswith("_fen") and type(value) is int:
        return f"{value / 100:.2f}元（{value}分）"
    return value


def context_message(edits: list[dict]) -> dict | None:
    """放进模型上下文的系统消息：卡片当前值以本人修改后的为准。"""
    if not edits:
        return None
    import json
    lines = [{"card_type": item["card_type"], "card_id": item["card_id"],
              **({"action": "本人取消了这张卡"} if item.get("action") == "cancel" else {}),
              "changes": [{"field": change["field"], "before": _shown(change["field"], change["before"]),
                           "after": _shown(change["field"], change["after"])} for change in item["changes"]]}
             for item in edits]
    return {"role": "system", "content":
            "本人卡片修改通知：在 recent_turns 最后一轮之后、本条用户消息之前，本人直接在任务卡上做了以下修改，"
            "已写入卡片。before 是修改前的值，after 是卡片现在的值。对话历史中提到的旧值已被本人改掉："
            "回答或办理时直接以 after 为准，不要先说旧值再纠正；本人的修改无需再次确认，也不要改回。"
            + json.dumps(lines, ensure_ascii=False)}
