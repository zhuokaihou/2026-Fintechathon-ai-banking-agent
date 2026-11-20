"""理财可信页面入口；银行事实只通过内部HTTP获取。"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database.connection import get_db
from ..domain.wealth_risk import QUESTIONS, QUESTIONNAIRE_VERSION
from ..integrations.bank_api import BankApiError, BankResponseUnknown
from ..integrations.wealth_bank_api import HttpWealthBankApi
from ..integrations import wealth_authorization as policy
from ..middleware.auth import get_current_user
from ..models.wealth import WealthProfileORM
from ..schemas.wealth import AssessmentSubmission, InvestmentCommand, PersonalConfirmation, StrongVerification, PlanVerification, PlanVersion, PlanConfirmation
from ..services.orchestration.wealth import planning, trading
from ..schemas.wealth import WealthResearchQuery,WealthContextChange,StrictRequest
from pydantic import Field
from ..schemas.wealth_selection import PortfolioPrepare
from ..schemas.wealth_assets import AssetSummary
from ..schemas.wealth_returns import ReturnsQuery, WealthReturns
from ..schemas.wealth_redemption import RedemptionRequest, RedemptionBatch
from ..schemas.wealth_target_purchase import TargetPurchaseBatch
from ..schemas.wealth_action import WealthActionV1, WealthActionResultV1
from ..services.orchestration.wealth_portfolio_source import get_portfolio_source


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/wealth", tags=["wealth"])


def get_wealth_bank() -> HttpWealthBankApi:
    """可替换HTTP客户端用于隔离集成测试。"""
    return HttpWealthBankApi()


async def nova_prepare_guard(http_request,db,user_id):
    task_id=http_request.headers.get('X-Nova-Wealth-Task')
    if task_id:
        from ..services.ai.wealth_cards import require_card
        card=await require_card(db,user_id,task_id)
        if card.data.get('pending_backtrack'):
            raise policy.WealthPolicyError('请先在卡片确认或取消回退','BACKTRACK_PENDING',409)


async def nova_link_result(http_request,db,user_id,result):
    task_id=http_request.headers.get('X-Nova-Wealth-Task')
    if task_id:
        from ..services.ai.wealth_cards import link_plan
        plan_id=result.get('execution_plan_id') or (result.get('plan') or {}).get('plan_id')
        await link_plan(db,user_id,task_id,plan_id)


async def require_current_portfolio(http_request,db,user_id,plan_id):
    """Unsubmitted execution cannot authorize a superseded A proposal.

    Submitted/unknown original operations remain recoverable independently of
    ephemeral conversation/portfolio records; this never cancels bank orders.
    """
    row=await planning.owned_plan(db,user_id,plan_id)
    if not row.data.get('portfolio_id') or any(i['status']!='AWAITING_CONFIRMATION' for i in row.data.get('items',[])):return
    source=get_portfolio_source(http_request)
    current=await source.owned_plan(db,user_id,row.data['portfolio_id'])
    if (current['version'],current['snapshot_id'])!=(row.data['portfolio_version'],row.data['portfolio_snapshot_id']):
        raise policy.WealthPolicyError('整体目标已修订，请重新准备并确认','STALE_PORTFOLIO',409)


@router.post('/actions', response_model=WealthActionResultV1)
async def structured_action(request: WealthActionV1, http_request: Request,
        user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
        bank: HttpWealthBankApi = Depends(get_wealth_bank)):
    from ..services.orchestration.wealth.actions import dispatch
    try:
        await nova_prepare_guard(http_request,db,user['user_id'])
        result = await dispatch(db,user['user_id'],bank,request,
            getattr(http_request.app.state,'wealth_action_handlers',None),
            getattr(http_request.app.state,'wealth_portfolio_source',None))
        task_id=http_request.headers.get('X-Nova-Wealth-Task')
        if task_id:
            from ..services.ai.wealth_cards import require_card
            await policy.lock_profile(db,user['user_id'])
            card=await require_card(db,user['user_id'],task_id)
            card.data={**card.data,'action_session_ids':sorted(set(card.data.get('action_session_ids',[])+[result['session_id']]))}
            await db.commit()
        if request.action=='prepare_purchase' and result.get('status')=='ok':
            await nova_link_result(http_request,db,user['user_id'],result.get('data') or {})
        return result
    except (BankApiError,policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post('/target-purchases/prepare')
async def prepare_target_purchases(request: TargetPurchaseBatch, http_request: Request, user: dict=Depends(get_current_user),
        db:AsyncSession=Depends(get_db), bank:HttpWealthBankApi=Depends(get_wealth_bank)):
    from ..services.orchestration.wealth.trading import prepare_target_purchase as prepare
    try:
        await nova_prepare_guard(http_request,db,user['user_id'])
        result = await prepare(db, user['user_id'], bank, request)
        await nova_link_result(http_request,db,user['user_id'],result)
        return result
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post('/redemptions/prepare')
async def prepare_redemptions(request: RedemptionBatch, http_request: Request, user: dict=Depends(get_current_user),
        db:AsyncSession=Depends(get_db), bank:HttpWealthBankApi=Depends(get_wealth_bank)):
    from ..services.orchestration.wealth.trading import prepare_redemption_batch as prepare
    try:
        await nova_prepare_guard(http_request,db,user['user_id'])
        result = await prepare(db, user['user_id'], bank, request)
        await nova_link_result(http_request,db,user['user_id'],result)
        return result
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post('/redemptions/preview')
async def redemption_preview(request: RedemptionRequest,user:dict=Depends(get_current_user),
        db:AsyncSession=Depends(get_db),bank:HttpWealthBankApi=Depends(get_wealth_bank)):
    from uuid import uuid4
    try:
        converted=await bank.call('POST','/redemptions/preview',{
            **request.model_dump(mode='json'),'subject_user_id':user['user_id'],'operation_id':'WO'+uuid4().hex})
        view=converted['preview']
        row=await policy.new_preview_authorization(db,user['user_id'],InvestmentCommand.model_validate(view['command']))
        await db.commit()
        converted['preview']={**view,'authorization_id':row.authorization_id,'authorization_status':row.status,
                              'expires_at':policy.aware(row.expires_at).isoformat()}
        return converted
    except (BankApiError,policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.get('/returns', response_model=WealthReturns)
async def actual_returns(query: ReturnsQuery = Query(), user: dict = Depends(get_current_user),
                         bank: HttpWealthBankApi = Depends(get_wealth_bank)):
    try:
        return await bank.call('POST', '/returns', {**query.model_dump(mode='json'), 'subject_user_id': user['user_id']})
    except BankApiError as error:
        fail(error)


@router.post('/portfolio/plans/{portfolio_id}/prepare')
async def prepare_portfolio(portfolio_id: str, request: PortfolioPrepare, http_request: Request,
        user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
        bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    from ..services.orchestration.wealth.planning import prepare
    # Resolve inside the handler to preserve the established domain error shape.
    try:
        await nova_prepare_guard(http_request,db,user['user_id'])
        result = await prepare(db, user['user_id'], portfolio_id, request, bank, get_portfolio_source(http_request))
        await nova_link_result(http_request,db,user['user_id'],result)
        return result
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post('/plans/{plan_id}/continue-purchase')
async def continue_planning_purchase(plan_id:str,request:PlanVersion,http_request:Request,
        user:dict=Depends(get_current_user),db:AsyncSession=Depends(get_db),bank:HttpWealthBankApi=Depends(get_wealth_bank)):
    from ..services.orchestration.wealth.planning import continue_purchase
    try:
        from ..services.ai.wealth_cards import continuation_allowed
        await continuation_allowed(db,user['user_id'],plan_id)
        result = await continue_purchase(db,user['user_id'],plan_id,request.version,bank,get_portfolio_source(http_request))
        from ..services.ai.wealth_cards import link_continuation
        await link_continuation(db,user['user_id'],plan_id,(result.get('prepared') or {}).get('execution_plan_id'))
        return result
    except (BankApiError,policy.WealthPolicyError) as error:
        await db.rollback();fail(error)


def fail(error: BankApiError | policy.WealthPolicyError) -> None:
    """错误传递保留事实未知语义。"""
    code = "RESULT_UNKNOWN" if isinstance(error, BankResponseUnknown) else error.code
    # 冲突类错误的前端提示是归类后的说明，日志里保留原始错误码，便于核对具体原因。
    if error.status_code == 409:
        logger.warning("Wealth request conflict: code=%s", code)
    raise HTTPException(error.status_code, detail={"code": code, "message": error.message}) from error


@router.get('/products/{product_id}/detail')
async def product_detail(product_id:str,period:str='1y',product_version:int|None=Query(default=None,ge=1),user:dict=Depends(get_current_user),bank:HttpWealthBankApi=Depends(get_wealth_bank)):
    if period not in {'1m','3m','1y'}:raise HTTPException(422,detail={'code':'INVALID_CHART_RANGE'})
    try:return await bank.call('POST','/product-detail',{'subject_user_id':user['user_id'],'product_id':product_id,'period':period,'product_version':product_version})
    except BankApiError as error:fail(error)


@router.get('/contexts')
async def contexts(user: dict=Depends(get_current_user),bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST','/contexts',{'subject_user_id':user['user_id']})
    except BankApiError as error: fail(error)


@router.post('/contexts/select')
async def select_context(request: WealthContextChange,user: dict=Depends(get_current_user),bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST','/contexts/select',{**request.model_dump(),'subject_user_id':user['user_id']})
    except BankApiError as error: fail(error)


@router.post('/research')
async def research(request: WealthResearchQuery,user: dict=Depends(get_current_user),bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST','/research',{**request.model_dump(),'subject_user_id':user['user_id']})
    except BankApiError as error: fail(error)


class FundSearchRequest(StrictRequest):
    query: str = Field(default='', max_length=200)
    fund_type: str | None = Field(default=None, max_length=80)
    page: int = Field(default=1, ge=1, le=10000)
    page_size: int = Field(default=20, ge=1, le=60)


class FundDetailRequest(StrictRequest):
    code: str = Field(pattern=r'^\d{6}$')
    fetch_missing: bool = True


class FundCompareRequest(StrictRequest):
    codes: list[str] = Field(min_length=2, max_length=4)
    period: str = Field(default='1y', pattern='^(1m|3m|1y|since)$')


@router.post('/funds/compare')
async def fund_compare(request: FundCompareRequest, user: dict=Depends(get_current_user), bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST', '/funds/compare', {**request.model_dump(), 'subject_user_id':user['user_id']})
    except BankApiError as error: fail(error)


@router.post('/funds/search')
async def fund_search(request: FundSearchRequest, user: dict=Depends(get_current_user), bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST', '/funds/search', {**request.model_dump(), 'subject_user_id': user['user_id']})
    except BankApiError as error: fail(error)


@router.post('/funds/detail')
async def fund_detail(request: FundDetailRequest, user: dict=Depends(get_current_user), bank: HttpWealthBankApi=Depends(get_wealth_bank)) -> dict:
    try: return await bank.call('POST', '/funds/detail', {**request.model_dump(), 'subject_user_id': user['user_id']})
    except BankApiError as error: fail(error)


@router.post("/plans/{plan_id}/preview")
async def preview_plan(plan_id: str, request: PlanVersion, http_request: Request,user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db), bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    try:
        await require_current_portfolio(http_request,db,user['user_id'],plan_id)
        return await planning.preview_all(db, user["user_id"], plan_id, request.version, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/plans/{plan_id}/refresh-review")
async def refresh_purchase_review(plan_id: str, request: PlanVersion, http_request: Request,
        user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
        bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    try:
        await require_current_portfolio(http_request, db, user['user_id'], plan_id)
        return await planning.refresh_purchase_review(db, user['user_id'], plan_id, request.version, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/plans/{plan_id}/confirm")
async def confirm_plan(plan_id: str, request: PlanConfirmation,http_request: Request, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db), bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    try:
        await require_current_portfolio(http_request,db,user['user_id'],plan_id)
        return await planning.confirm_all(db, user["user_id"], plan_id, request, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/plans/{plan_id}/verify")
async def verify_plan(plan_id: str, request: PlanVerification,http_request: Request, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db), bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    try:
        await require_current_portfolio(http_request,db,user['user_id'],plan_id)
        return await planning.verify_all(db, user["user_id"], plan_id, request, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.get("/products")
async def products(request: Request, user: dict = Depends(get_current_user), bank: HttpWealthBankApi = Depends(get_wealth_bank), db: AsyncSession = Depends(get_db)) -> list[dict]:
    """鉴权客观产品探索，复用已确认的固定比赛材料。"""
    try:
        source=getattr(request.app.state,'wealth_portfolio_source',None)
        if source is not None and hasattr(source,'display_products'):
            return await source.display_products(db,user['user_id'],bank)
        return await bank.call('POST','/catalog',{'subject_user_id':user['user_id'],'facts_only':True,'policy_references':True})
    except (BankApiError,policy.WealthPolicyError) as error:
        fail(error)


@router.get("/compare")
async def compare(product_ids: str, user: dict = Depends(get_current_user),
                  bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> list[dict]:
    """2至4个唯一产品客观对比，全部字段来自银行。"""
    keys = product_ids.split(",")
    if not 2 <= len(keys) <= 4 or len(set(keys)) != len(keys):
        raise HTTPException(422, detail={"code": "INVALID_COMPARISON", "message": "请选择2至4个不同产品"})
    try:
        rows = await bank.selected_products(user['user_id'],keys)
        if len(rows) != len(keys):
            raise HTTPException(404, detail={"code": "PRODUCT_UNAVAILABLE", "message": "部分产品不存在"})
        return rows
    except BankApiError as error:
        fail(error)


@router.get("/questionnaire")
async def questionnaire(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict:
    """本人独立回答；AI不能提交问卷或选择答案。"""
    profile = await db.get(WealthProfileORM, user["user_id"])
    return {"version": QUESTIONNAIRE_VERSION, "profile_version": profile.version if profile else 1,
        "questions": [{"id": key, "title": title, "options": options} for key, title, options in QUESTIONS],
        "daily_limit": policy.ASSESSMENT_DAILY_LIMIT or None, "rolling_year_limit": policy.ASSESSMENT_ROLLING_YEAR_LIMIT or None,
        "notice": "比赛模拟量表，未经专业效度验证；请本人回答。" +
            (f"单日最多{policy.ASSESSMENT_DAILY_LIMIT}次；" if policy.ASSESSMENT_DAILY_LIMIT else "当前测试服务暂不限单日次数；") + (f"滚动12个月最多{policy.ASSESSMENT_ROLLING_YEAR_LIMIT}次" if policy.ASSESSMENT_ROLLING_YEAR_LIMIT else "当前测试服务暂不限滚动12个月次数")}


@router.post("/assessments")
async def assess(request: AssessmentSubmission, user: dict = Depends(get_current_user),
                 db: AsyncSession = Depends(get_db)) -> dict:
    """版本化评分与有效期。"""
    try:
        return await policy.submit_assessment(db, user["user_id"], request)
    except policy.WealthPolicyError as error:
        await db.rollback()
        fail(error)


@router.get("/assessments/current")
async def assessment(user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db)) -> dict | None:
    """本人最新评估，不返回敏感原始答案。"""
    row = await policy.latest_assessment(db, user["user_id"])
    return policy.assessment_view(row) if row else None


@router.post("/assessments/{assessment_id}/confirm")
async def confirm_assessment(assessment_id: str, user: dict = Depends(get_current_user),
                             db: AsyncSession = Depends(get_db)) -> dict:
    """明确确认最新结果。"""
    try:
        return await policy.confirm_assessment(db, user["user_id"], assessment_id)
    except policy.WealthPolicyError as error:
        await db.rollback()
        fail(error)


@router.get('/asset-summary', response_model=AssetSummary)
async def asset_summary(user: dict = Depends(get_current_user), bank: HttpWealthBankApi = Depends(get_wealth_bank)):
    """Current authorized debit scope; no caller-supplied identity or payment card."""
    try: return await bank.call('POST', '/asset-summary', {'subject_user_id': user['user_id']})
    except BankApiError as error: fail(error)


@router.get("/assets")
async def assets(user: dict = Depends(get_current_user), bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """现金、占款、持仓批次、应收、订单和亏损。"""
    try:
        return await bank.assets(user["user_id"])
    except BankApiError as error:
        fail(error)


@router.post("/previews/{authorization_id}/confirm")
async def confirm(authorization_id: str, request: PersonalConfirmation, user: dict = Depends(get_current_user),
                  db: AsyncSession = Depends(get_db), bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """聊天好的不能调用；必须明确绑定预览和披露版本。"""
    try:
        row = await policy.owned_authorization(db, user["user_id"], authorization_id)
        command = InvestmentCommand.model_validate(row.command)
        digest = row.param_digest
        await db.rollback()
        checked = await bank.precheck(user["user_id"], command)
        if checked['digest'] != digest:
            raise policy.WealthPolicyError('成交规则已更新，请重新预览并确认', 'PREVIEW_REQUIRED', 409)
        return await policy.record_confirmation(db, user["user_id"], authorization_id, request)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/previews/{authorization_id}/verify")
async def verify(authorization_id: str, request: StrongVerification, user: dict = Depends(get_current_user),
                 bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """验证码只进入可信验证组件和银行，不进入模型消息。"""
    try:
        return await bank.call("POST", "/verify", {"subject_user_id": user["user_id"],
            "authorization_id": authorization_id, **request.model_dump()})
    except BankApiError as error:
        fail(error)


@router.post("/previews/{authorization_id}/execute")
async def execute(authorization_id: str, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
                  bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """原号查询及受理；网络失败不以成功或失败覆盖未知事实。"""
    try:
        return await trading.execute(db, user["user_id"], authorization_id, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        fail(error)


@router.get("/orders/{operation_id}")
async def order(operation_id: str, user: dict = Depends(get_current_user),
                bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """原号恢复查询。"""
    try:
        return await bank.query(user["user_id"], operation_id)
    except BankApiError as error:
        fail(error)


@router.get("/orders/{operation_id}/cancellation-eligibility")
async def cancellation_eligibility(operation_id: str, user: dict = Depends(get_current_user),
                                  bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    try:
        return await bank.call("POST", f"/orders/{operation_id}/cancellation-eligibility", {"subject_user_id":user["user_id"]})
    except BankApiError as error:
        fail(error)


@router.get("/plans/{plan_id}/progress")
async def plan_progress(plan_id: str, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
                        bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """继续核对在途，不假造成功或释放未知占款。"""
    try:
        return await planning.progress(db, user["user_id"], plan_id, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


@router.post("/plans/{plan_id}/execute")
async def execute_plan(plan_id: str, request: PlanVersion,http_request: Request, user: dict = Depends(get_current_user), db: AsyncSession = Depends(get_db),
                       bank: HttpWealthBankApi = Depends(get_wealth_bank)) -> dict:
    """逐笔确认和验证全部满足后执行，纯购买批次原子占款。"""
    try:
        await require_current_portfolio(http_request,db,user['user_id'],plan_id)
        return await planning.execute(db, user["user_id"], plan_id, request.version, bank)
    except (BankApiError, policy.WealthPolicyError) as error:
        await db.rollback()
        fail(error)


