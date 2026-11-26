"""Explicit disposable admin fixtures. Seeded confirmations are synthetic evidence."""
from datetime import datetime, timedelta, timezone
import re

from ...domain.wealth_risk import QUESTIONS, QUESTIONNAIRE_VERSION
from ...domain.wealth_scenarios import SCENARIOS
from ...domain.wealth_synthetic import fingerprint
from ...integrations import wealth_authorization as policy
from ...models import UserORM
from ...models.wealth import WealthAssessmentORM, WealthOrderORM, WealthProfileORM
from ...models.wealth_research import WealthContextORM, WealthResearchProductORM
from ...schemas.wealth import AssessmentSubmission, InvestmentCommand, PersonalConfirmation
from ...security.sms import MockSmsProvider, get_sms_provider
from . import wealth_research as research, wealth_service as bank
from .audit_service import record_bank_event
from .data_service import send_sms_challenge
from .wealth_fixture_baseline import freeze


async def _purchase(db, context, phone, product_id, amount_fen):
    user_id = context.user_id
    operation_id = 'WFIX' + fingerprint([user_id, product_id, 'purchase'])[:32]
    existing = await db.get(WealthOrderORM, operation_id)
    if existing is not None:
        if existing.user_id != user_id or existing.account_id != context.account_id:
            raise ValueError('场景订单编号已属其他账户')
        return bank.order_view(existing)

    provider = get_sms_provider()
    if not isinstance(provider, MockSmsProvider):
        raise ValueError('场景初始化只支持显式模拟短信通道')
    product = await db.get(WealthResearchProductORM, f'{context.dataset_key}:{product_id}')
    if product is None:
        raise ValueError('场景产品资料缺失')
    draft = InvestmentCommand(
        operation_id=operation_id, product_id=product_id, product_version=product.data['product_version'],
        disclosure_version=product.data['disclosure_version'], account_id=context.account_id,
        direction='purchase', amount_fen=amount_fen,
    )
    preview = await bank.precheck(db, user_id, draft)
    command = InvestmentCommand.model_validate(preview['command'])
    authorization = await policy.new_preview_authorization(db, user_id, command)
    authorization_id, digest = authorization.authorization_id, authorization.param_digest
    await db.commit()
    await policy.record_confirmation(db, user_id, authorization_id, PersonalConfirmation(
        digest=digest, disclosure_version=command.disclosure_version, accepted=True,
    ))

    challenge = await send_sms_challenge(db, user_id, 'wealth', authorization_id)
    inbox = provider.messages_for(phone, 1)
    code = re.search(r'验证码 (\d{6})', inbox[0].content) if inbox else None
    if code is None:
        raise ValueError('模拟收件箱未收到场景验证码')
    await bank.verify_authorization(db, user_id, authorization_id, code.group(1),
                                    method='sms', challenge_id=challenge['challenge_id'])
    return (await bank.accept_many(db, user_id, [(command, authorization_id)]))[0]


async def initialize_all(db) -> list[dict]:
    results = []
    for index, (scenario, fixture) in enumerate(SCENARIOS.items(), 1):
        user_id = f'WSC{index:02}'
        phone = f'1399000{index:04}'
        user = await db.get(UserORM, user_id)
        if user is None:
            db.add(UserORM(user_id=user_id, name='虚构场景' + fixture['label'], phone=phone,
                           id_card='fictional-scenario', status='active'))
            await db.flush()
        elif user.id_card != 'fictional-scenario' or user.phone != phone:
            raise ValueError('场景账号编号已属其他用户')

        result = await research.initialize(db, user_id, scenario, fixture.get('balance_fen', 2_000_000))
        context = await db.get(WealthContextORM, result['context_id'])
        retired = fixture.get('deferred_execution_retired', False)
        view = {**result, 'account_id': context.account_id, 'user_id': user_id, 'phone': phone,
                'scenario': scenario, 'ready': True, 'deferred_execution_retired': retired}
        if context.data.get('fixture_ready'):
            results.append(view)
            continue

        profile = await db.get(WealthProfileORM, user_id)
        profile_version = profile.version if profile is not None else 1
        assessment = await policy.latest_assessment(db, user_id)
        if assessment is None or assessment.profile_version != profile_version:
            choice = 1 if fixture.get('capacity') == 2 else 3
            created = await policy.submit_assessment(db, user_id, AssessmentSubmission(
                questionnaire_version=QUESTIONNAIRE_VERSION, profile_version=profile_version,
                adult=True, full_capacity=True, answers={key: choice for key, _, _ in QUESTIONS},
            ))
            assessment = await db.get(WealthAssessmentORM, created['assessment_id'])
        if assessment.confirmed_at is None:
            await policy.confirm_assessment(db, user_id, assessment.assessment_id)

        selection = await research.context_list(db, user_id)
        if selection['selected'] != context.context_id:
            await research.select_context(db, user_id, context.context_id, selection['version'])
        if fixture.get('seed_holding') or fixture.get('accepted'):
            if fixture.get('locked'):
                context.data = {**context.data, 'business_at': '2026-09-30T14:00:00+08:00'}
                await db.commit()
            amount = 900_000 if fixture.get('second_share') else 100_000
            bought = await _purchase(db, context, phone, fixture['target'], amount)
            if fixture.get('second_share'):
                await _purchase(db, context, phone, 'S008', amount)
            context.data = {**context.data, 'fixture_operation_id': bought['operation_id']}
        if fixture.get('expired_assessment'):
            assessment.expires_at = datetime.now(timezone.utc) - timedelta(days=1)

        context.data = {**context.data, 'fixture_ready': True, 'seeded_identity_confirmation_is_synthetic': True,
                        'deferred_execution_retired': retired}
        await freeze(db, context)
        record_bank_event(db, event_key=context.context_id + ':fixture-ready', subject_user_id=user_id,
                          action='investment_scenario_fixture', result='success',
                          facts={'context_id': context.context_id, 'scenario': scenario, 'synthetic_confirmation': True},
                          decision_chain=['explicit_admin_fixture', 'not_human_confirmation', 'bank_rules_used_for_orders'])
        await db.commit()
        results.append(view)
    return results
