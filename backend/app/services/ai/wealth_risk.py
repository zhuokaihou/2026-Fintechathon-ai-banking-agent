"""NOVA 理财风险评估工具：打开问卷、提交与确认评估结果。"""
from copy import deepcopy
import hashlib
from ...models.wealth import WealthConversationORM
from ...models.wealth_research import WealthChatRequestORM
from ...integrations.wealth_bank_api import HttpWealthBankApi
from ...integrations.wealth_authorization import lock_profile
from ...domain.time import utc_now
from ...schemas.wealth_agent import WealthIntent
from ...schemas.wealth_agent import WealthRiskArguments
from .wealth_cards import cards
from .wealth_cards import owner
from .wealth_cards import reject
from .wealth_cards import require_card


def _validate_arguments(arguments, question_map):
    for key, value in arguments.answers.items():
        if key not in question_map or type(value) is not int or not 0 <= value <= 3:
            reject('风险问卷题目或选项无效', 'ASSESSMENT_ANSWER_INVALID', 422)
    if arguments.action == 'submit' and not arguments.adult_declared:
        reject('请本人明确声明成年且具有完全民事行为能力', 'ASSESSMENT_DECLARATION_REQUIRED', 422)
    if arguments.action == 'confirm' and not arguments.confirm_requested:
        reject('请本人明确确认风险评估结果', 'ASSESSMENT_CONFIRMATION_REQUIRED', 422)


def _find_target(arguments, current):
    """本次操作的风险评估卡；未指定时仅在唯一一张时自动选用。"""
    def risk_target(card):
        return (not card.get('closed') and
                (card.get('command', {}).get('kind') == 'assessment' or
                 arguments.action in {'answer', 'submit', 'confirm'} and card.get('assessment_pending')))
    target = next((c for c in current if c['task_id'] == arguments.task_id and risk_target(c)), None)
    if arguments.task_id and target is None:
        reject('所指风险评估卡不存在或已关闭', 'ASSESSMENT_CARD_NOT_FOUND', 404)
    if target is None and arguments.action in {'answer', 'submit', 'confirm'}:
        candidates = [c for c in current if risk_target(c)]
        if len(candidates) > 1:
            reject('有多张风险评估卡，请明确要继续哪一张', 'ASSESSMENT_CARD_AMBIGUOUS')
        target = candidates[0] if candidates else None
    return target


def _new_card_id(user, session, request_id, argument_key):
    return 'NW' + hashlib.sha256(f'{user}:{session}:{request_id}:risk:{argument_key}'.encode()).hexdigest()[:40]


def _assessment_command():
    command = WealthIntent(kind='assessment').model_dump(mode='json')
    command['products'] = []
    return command


async def _open_or_answer(db, user, session, context, arguments, target, answers, facts, valid, argument_key):
    """打开、重新评估或记录答案：更新已有评估卡，或新建一张。"""
    action = arguments.action
    if target:
        row = await require_card(db, user, target['task_id'])
        data = deepcopy(row.data)
        data['request_id'] = context.request_id
        if action in {'open', 'reassess'}:
            data['reassess_open'] = action == 'reassess'
        else:
            data['reassess_open'] = data.get('reassess_open', False)
        if action == 'reassess':
            data['assessment_pending'] = True
            data['reassess_started_at'] = utc_now().isoformat()
        if action == 'answer':
            data.setdefault('view_context', {})['risk_answers'] = answers
        row.data = data
        row.version += 1
        return
    data = {'nova_session_id': session, 'request_id': context.request_id,
            'context_id': facts['context_id'] if facts else '',
            'command': _assessment_command(), 'view_context': {'risk_answers': answers},
            'assessment_pending': not valid or action == 'reassess',
            'reassess_open': action == 'reassess'}
    if action == 'reassess':
        data['reassess_started_at'] = utc_now().isoformat()
    data['closed'] = False
    db.add(WealthConversationORM(session_id=_new_card_id(user, session, context.request_id, argument_key),
                                 user_id=user, version=1, data=data))


async def _record_result(db, user, session, context, target, answers, facts, result, argument_key):
    """提交或确认后，把答案和是否已确认写回评估卡。"""
    if target:
        row = await require_card(db, user, target['task_id'])
        data = deepcopy(row.data)
        data['request_id'] = context.request_id
        data.setdefault('view_context', {})['risk_answers'] = answers
        data['assessment_pending'] = not result['confirmed']
        if result['confirmed']:
            data['reassess_open'] = False
        row.data = data
        row.version += 1
        return
    db.add(WealthConversationORM(session_id=_new_card_id(user, session, context.request_id, argument_key),
                                 user_id=user, version=1, data={
        'nova_session_id': session, 'request_id': context.request_id, 'context_id': facts['context_id'],
        'command': _assessment_command(), 'view_context': {'risk_answers': answers},
        'assessment_pending': not result['confirmed'], 'closed': False}))


async def manage_risk(arguments: WealthRiskArguments, context):
    """风险评估工具：打开问卷、记录本人答案、提交和确认评估结果。"""
    if not context.session_id or not context.request_id:
        return {'error': 'WEALTH_CONTEXT_REQUIRED', 'message': '缺少理财会话上下文'}
    db, user, session = context.db, context.user_id, context.session_id
    await owner(db, user, session)
    from ...integrations.wealth_authorization import latest_assessment, aware, submit_assessment, confirm_assessment
    from ...schemas.wealth import AssessmentSubmission
    from ...domain.wealth_risk import QUESTIONS, QUESTIONNAIRE_VERSION
    question_map = {key: (index, title, options) for index, (key, title, options) in enumerate(QUESTIONS, 1)}
    _validate_arguments(arguments, question_map)
    assessment = await latest_assessment(db, user)
    valid = bool(assessment and assessment.confirmed_at and aware(assessment.expires_at) > utc_now())
    capacity_level = assessment.result['capacity_level'] if valid else None
    argument_key = arguments.model_dump_json(exclude_none=True)
    request_key = 'NWREQ' + hashlib.sha256(f'{user}:{session}:{context.request_id}:risk:{argument_key}'.encode()).hexdigest()[:40]
    repeated = await db.get(WealthChatRequestORM, request_key)
    if repeated:
        return {'reply': repeated.response['reply'], 'trusted_reply': repeated.response['reply'],
                'wealth_cards': await cards(db, user, session)}
    facts = await HttpWealthBankApi().assets(user)
    if not facts.get('context_id'):
        reject('理财账户范围暂不可用，请重试', 'STALE_CONTEXT')
    await db.rollback()
    profile = await lock_profile(db, user)
    await owner(db, user, session)
    repeated = await db.get(WealthChatRequestORM, request_key, populate_existing=True)
    if repeated:
        return {'reply': repeated.response['reply'], 'trusted_reply': repeated.response['reply'],
                'wealth_cards': await cards(db, user, session)}
    target = _find_target(arguments, await cards(db, user, session))
    answers = dict((target or {}).get('view_context', {}).get('risk_answers') or {})
    answers.update(arguments.answers)
    if arguments.action == 'submit':
        if set(answers) != set(question_map):
            reject('请先完整回答九道风险评估题', 'ASSESSMENT_INCOMPLETE', 422)
        submission = AssessmentSubmission(questionnaire_version=QUESTIONNAIRE_VERSION, profile_version=profile.version,
                                          adult=True, full_capacity=True, answers=answers)
        result = await submit_assessment(db, user, submission)
        reply = f"风险评估已提交，结果为 R{result['capacity_level']}；请由本人确认评估结果后继续理财。"
    elif arguments.action == 'confirm':
        latest = await latest_assessment(db, user)
        if latest is None:
            reject('尚无可确认的风险评估', 'ASSESSMENT_NOT_FOUND', 404)
        result = await confirm_assessment(db, user, latest.assessment_id)
        reply = f"已确认风险评估等级 R{result['capacity_level']}，现在可以继续理财操作。"
    else:
        await _open_or_answer(db, user, session, context, arguments, target, answers, facts, valid, argument_key)
        if valid and arguments.action == 'open':
            reply = f"当前已确认的风险评估等级为 R{capacity_level}。请在卡片中选择是否重新评估。"
        elif arguments.action == 'answer':
            reply = '已记录本人回答；请继续完成问卷。'
        else:
            reply = '已打开风险评估表单，请由本人回答并确认。'
    if arguments.action in {'submit', 'confirm'}:
        await _record_result(db, user, session, context, target, answers, facts, result, argument_key)
    digest = hashlib.sha256((context.original_message or '').encode()).hexdigest()
    db.add(WealthChatRequestORM(request_key=request_key, user_id=user, digest=digest, status='COMPLETED',
                                response={'session_id': session, 'reply': reply, 'trusted_reply': reply},
                                started_at=utc_now()))
    await db.commit()
    return {'reply': reply, 'trusted_reply': reply, 'wealth_cards': await cards(db, user, session)}
