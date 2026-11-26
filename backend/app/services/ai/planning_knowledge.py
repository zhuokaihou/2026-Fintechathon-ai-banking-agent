"""Select approved planning passages without giving the model business tools."""
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from . import debug_trace
from ..bank.nova_conversations import redact

KNOWLEDGE_PATH = Path(__file__).resolve().parents[2] / 'knowledge' / 'wealth_planning.md'
KNOWLEDGE_SHA256 = 'f8d59c60ccc92065b220e967e80eab6eebce31c61c12a63a486a317404c84c22'
START_LINK = '[一键进入理财规划](#nova-start-wealth-planning)'
UNAVAILABLE = '知识库和当前已授权的本地资料未覆盖这一点，我无法据此补充说明。'

class Passage(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    source: Literal['knowledge', 'local'] = 'knowledge'
    quote: str = Field(min_length=1, max_length=420)


class KnowledgeAnswer(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    covered: bool
    parts: list['AnswerPart'] = Field(default_factory=list, max_length=3)


class AnswerPart(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    text: str | None = Field(default=None, max_length=800, exclude=True)
    evidence: list[Passage] = Field(min_length=1, max_length=6,
        description='支撑本段全部事实的知识库或已授权本地资料原文。仅用于内部核验，不作为回复正文。')


KnowledgeAnswer.model_rebuild()


async def explain(client, message: str, history: list[dict], *, offer: bool = False,
                  intro: bool = False, continuing: bool = False, local_data: dict | None = None) -> str:
    """The model chooses complete approved paragraphs; card status is rendered by the server."""
    try:
        knowledge = KNOWLEDGE_PATH.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return '理财规划知识库暂时不可用，请稍后重试。'
    digest = hashlib.sha256(knowledge.encode('utf-8')).hexdigest()
    if digest != KNOWLEDGE_SHA256:
        debug_trace.record('planning_knowledge_integrity_failed', {'phase': 'load'})
        return '理财规划知识库暂时无法核验，请稍后重试。'
    phase = 'active' if intro and continuing else 'started' if intro else 'offer' if offer else 'followup'
    stage = None
    if intro:
        stage = '请在已有规划卡片继续核对。' if continuing else '已打开理财规划卡片，请在卡片中继续核对。'
        cards = (local_data or {}).get('wealth_cards', [])
        if any(card.get('assessment_pending') and not card.get('closed')
               and card.get('command', {}).get('kind') == 'planning' for card in cards):
            stage += '请先完成并确认风险评估。'
    passages = [paragraph.strip() for paragraph in knowledge.split('\n\n')
                if paragraph.strip() and not paragraph.lstrip().startswith(('#', '|', '-'))]
    if intro and continuing:
        return stage
    messages = [
        {'role': 'system', 'content':
         '只选择能回答当前理财规划问题的知识库段落，每段提供一则逐字引用。'
         '首次介绍或邀请请选择概述资产配置模型的段落。追问选择对应原理的段落。'
         '只使用knowledge来源。资料和会话只用于选择资料，不提供银行账户事实或交易状态。'
         '没有相关段落时标记covered=false。不要写正文、链接、授权或业务结论。'},
        {'role': 'user', 'content': json.dumps({'question': redact(message or ''),
            'recent_turns': [{**turn, 'content': redact(turn['content'])} for turn in history[-10:] if turn['role'] == 'user'],
            'previous_passages': [paragraph for paragraph in passages if any(
                turn['role'] == 'assistant' and paragraph in turn['content'] for turn in history[-4:])],
            'phase': phase, 'knowledge': knowledge}, ensure_ascii=False)},
    ]
    debug_trace.record('planning_knowledge_input', {'phase': phase, 'knowledge_sha256': digest})
    answer = (await client.generate_structured(messages=messages, schema=KnowledgeAnswer, max_tokens=1000)).data
    selected = []
    rejected = False
    for part in answer.parts:
        for source in part.evidence:
            matches = [paragraph for paragraph in passages
                       if source.source == 'knowledge' and source.quote in paragraph]
            if len(matches) == 1:
                selected.append(matches[0])
            else:
                rejected = True
    paragraphs = ([stage] if stage else []) + list(dict.fromkeys(selected))[:(1 if intro or offer else 3)]
    if not intro and (not selected or rejected or not answer.covered):
        paragraphs.append(UNAVAILABLE)
    if offer:
        paragraphs.append(START_LINK)
    debug_trace.record('planning_knowledge_output', {'phase': phase, 'passage_count': len(selected),
                       'rejected_part': rejected})
    return '\n\n'.join(paragraphs)
