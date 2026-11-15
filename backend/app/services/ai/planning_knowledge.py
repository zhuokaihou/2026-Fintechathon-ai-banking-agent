"""Select approved planning passages without giving the model business tools."""
import hashlib
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from . import debug_trace

KNOWLEDGE_PATH = Path(__file__).resolve().parents[2] / 'knowledge' / 'wealth_planning.md'
KNOWLEDGE_SHA256 = 'f8d59c60ccc92065b220e967e80eab6eebce31c61c12a63a486a317404c84c22'
START_LINK = '[一键进入理财规划](#nova-start-wealth-planning)'
UNAVAILABLE = '知识库和当前已授权的本地资料未覆盖这一点，我无法据此补充说明。'

ROUTING_RULES = '''同时判断理财规划对话类型 planning_mode，只依据语义和最近对话，不靠词语匹配：
offer：必须确认用户希望实际办理投资操作，并逐项核对全部已开放投资功能仍无法承接，才先解释规划作用并邀请进入，不创建任务。仅未决定进入规划、未选产品、未给金额、未完成评估，都不是offer的理由。
explain：询问理财规划、资产配置模型的作用、理论、算法或相关追问，包括对上一轮解释的指代；询问、假设、拒绝不代表启动。
start：用户本轮明确要求启动理财规划，或对先前进入邀请作出明确同意。start_quote逐字引用本轮确认原文；历史邀请不是确认。
none：其他已有功能（产品推荐/详情、持仓、收益、申赎、转账等），以及正常补充已有任务。不能把具体功能降级为规划邀请。
类别购买/配置诉求已有按类别目标推荐承接，包括可快速赎回、银行理财、债券基金、混合基金、权益基金；产品未选定也先打开类别候选。语气委婉不改变其办理意图。investment_function和investment_category按语义填写。
只有询问、假设、否定或无法确认希望实际投资操作时，不引导启动规划；说明对应问题或追问需要办理的具体事项。offer必须给出investment_action_quote及unmatched_investment_reason，且investment_function只能为none。
指名某个产品名称、名称片段或代码的投资/购买需求属于已有目标产品推荐功能，即使名称不完整也应进入名称搜索候选，不归为整体规划邀请；由plan_wealth填写kind=recommend和name_query，不替用户选定具体产品。
不要将笼统投资愿望等同于启动；明确要求做理财规划则可start，不必重复确认。解释与追问只能使用附件知识库及已授权本地数据，不能联网或用模型记忆补足。'''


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
        {'role': 'user', 'content': json.dumps({'question': message,
            'recent_turns': [turn for turn in history[-10:] if turn['role'] == 'user'],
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
