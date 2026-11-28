"""Read-only bill cards the model chose to show, built from verified tool results, never from prose.

Only three query results can become a card: the bill overview, budget usage and the cashflow
projection. A card appears only when the model called the tool with display=true, which it
sets when that result is the answer the user should see; lookups made for later steps stay
text-only. Snapshots are immutable and encrypted; restoring a conversation returns the
original query-time snapshot.
"""
import hashlib
import json
import logging
from decimal import Decimal
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from sqlalchemy import select
from pydantic import ValidationError
from ...models.nova_bill_result import NovaBillResultORM as Snapshot
from ...schemas.nova_bill_results import BillResultCard
from . import nova_conversations as conversations
from .nova_conversations import owned

logger = logging.getLogger(__name__)
TOOLS = {
    'get_bill_analysis': ('analysis', '收支概览', 'bills.analysis'),
    'get_budget_status': ('budgets', '预算使用情况', 'bills.budgets'),
    'project_cashflow': ('cashflow', '现金流预测', 'bills.cashflow'),
}
KINDS = {kind for kind, _, _ in TOOLS.values()}
CATEGORIES = {'dining':'餐饮','shopping':'购物','transport':'交通','entertainment':'娱乐','subscription':'订阅','education':'学习','other':'其他'}


def text(value):
    return conversations.redact(str(value or ''))[:1000]


def when(value):
    at=datetime.fromisoformat(value.replace('Z','+00:00'))
    if at.tzinfo is None:raise ValueError('TIMEZONE_REQUIRED')
    return at.astimezone(ZoneInfo('Asia/Shanghai')).strftime('%Y-%m-%d %H:%M')


def metric(label, amount=None, value=None):
    if amount is not None and type(amount) is not int:
        raise ValueError('NON_INTEGER_CENTS')
    return {'label':label,'amount_fen':amount,'text':text(value) if value is not None else None}


def metrics(data, fields):
    return [metric(label, data[key]) for key,label in fields if key in data]


def yuan(value):
    if type(value) is not int:
        raise ValueError('NON_INTEGER_CENTS')
    return f'¥{Decimal(value)/100:,.2f}'


def row(title, description='', badge='', values=None, target=None, progress=None):
    return {'title':text(title),'description':text(description),'badge':text(badge),
            'metrics':values or [],'target':target,'progress':float(progress) if progress is not None else None}


def chart(title, kind, series):
    return {'title':title,'type':kind,'series':series}


def target(section, subsection=None, **values):
    return {'section':section,'subsection':subsection,**values}


def requested(item) -> bool:
    """The model asked to show this result; arguments are stored as the JSON it sent."""
    arguments = item.get('arguments')
    try:
        arguments = json.loads(arguments) if isinstance(arguments, str) else arguments
    except ValueError:
        return False
    return isinstance(arguments, dict) and arguments.get('display') is True


def build(item, evidence, request_id):
    kind,title,source = TOOLS[item['name']]
    result = item['result']
    if result.get('source') != source or result.get('amount_unit') != 'fen' or result.get('currency') != 'CNY' or result.get('data_kind') != 'simulated_bank':
        raise ValueError('UNVERIFIED_RESULT_ENVELOPE')
    d = result['data']
    query = d.get('query') or {}
    query_target = {k:v for k,v in query.items() if k in {'period','date','account_id','category','tag_id'}}
    card = dict(version=1,result_id='',request_id=request_id,kind=kind,title=title,summary='',
        as_of=result['as_of'],scope=['模拟银行数据 · CNY','指定账户' if query.get('account_id') else '本人授权账户范围'],
        notices=[text(n) for n in d.get('notices',[])],metrics=[],charts=[],rows=[],total=d.get('total'),
        has_more=bool(d.get('has_more')),target=target('overview',query=query_target),
        evidence_id=evidence.evidence_id,content_hash=evidence.content_hash)
    if query.get('date'):
        card['scope'].append(('年度' if query.get('period')=='year' else '月度')+'账期 '+query['date'])
    if query.get('category'):
        card['scope'].append('分类：'+CATEGORIES.get(query['category'],'其他'))
    if query.get('tag_id'):
        card['scope'].append('已应用标签筛选')
    if kind == 'analysis':
        totals = d['totals']
        card['scope'].append('对比区间：'+when(d['previous_start'])+' — '+when(d['previous_end_exclusive'])+'（不含终点）')
        card['metrics'] = metrics(totals,[('net_consumption_fen','净消费'),('inflow_fen','报告流入'),('outflow_fen','报告流出'),('net_inflow_fen','报告净流入'),('consumption_fen','消费原额'),('refund_fen','退款')])
        card['summary'] = f"本期净消费 {yuan(totals['net_consumption_fen'])}，消费原额较可比上期变化 {yuan(d['change_fen'])}。"
        card['notices'] += ['报告流入流出包含转账；理财申赎不参与账单。消费原额、退款与净消费分开统计。']
        if d['partial']:
            card['notices'].append('本期尚未结束；以上为截至查询时点的数据，上期按同期比较。')
        points=[{'label':text(c['label']),'value_fen':c['amount_fen'],'target':target('transactions',query={**query_target,'category':c['category']})} for c in d['categories']]
        card['charts'].append(chart('消费分类 · 原额','bar',[{'name':'消费原额','points':points}]))
        card['charts'].append(chart('消费趋势','line',[{'name':'消费原额','points':[{'label':p['date'],'value_fen':p['consumption_fen']} for p in d['trend']]}]))
        pending=[r for r in d.get('anomalies',[]) if r.get('review_status','pending')=='pending']
        if pending:card['notices'].append('当前返回的异常中有 '+str(len(pending))+' 项待核对；异常提示不认定欺诈。')
        card['target']=target('transactions',query=query_target)
    elif kind == 'budgets':
        card['target']=target('budgets',budget_month=d['month'])
        card['scope']=['模拟银行数据 · CNY','预算月份 '+d['month'],'预算按各项账户及分类范围计算，不沿用标签筛选']
        for r in d['items']:
            badge='已停用' if not r['active'] else {'exceeded':'已超支','warning':'接近上限','projected_exceeded':'预计超支','ok':'未触发预警'}.get(r['status'],r['status'])
            description=('指定账户' if r['account_id'] else '全部账户')+f" · 使用 {r['usage_percent']}% · 预警线 {r['warning_percent']}%"
            if not r.get('projection_has_variable_baseline'):description+=' · 消费样本不足，月底估计仅含已知部分'
            card['rows'].append(row(CATEGORIES.get(r['category'],'总预算'),description,badge,metrics(r,[('amount_fen','预算'),('spent_fen','已用净消费'),('remaining_fen','剩余'),('projected_spending_fen','月底估计')]),card['target'],r['usage_percent']))
        card['notices'].append('预算预警属于估计，未触发预警不保证未来不会超支。')
    else:
        card['target']=target('forecast','cashflow',account_id=d['account_id'])
        card['scope']=['模拟银行数据 · CNY',f"从查询时起预测 {d['days']} 天",'指定储蓄账户' if d['account_id'] else '全部有效储蓄账户']
        card['metrics']=metrics(d,[('opening_available_fen','期初可用现金'),('baseline_end_fen','基准期末估计'),('scenario_end_fen','情景期末估计'),('scenario_saving_fen','情景差额')])
        scenario=d['scenario']
        if scenario.get('extra_daily_spending_fen'):
            card['scope'].append('每日额外开销假设 '+yuan(scenario['extra_daily_spending_fen']))
        for r in scenario['reductions']:
            card['scope'].append(CATEGORIES.get(r['category'],'其他')+f"减少 {r['percent']}%（假设）")
        if scenario['excluded_subscription_ids']:card['scope'].append(f"假设排除 {len(scenario['excluded_subscription_ids'])} 项订阅，尚未取消")
        for r in scenario.get('one_off_events',[]):card['scope'].append(f"临时假设：{text(r['label'])} · {r['at']} · {yuan(r['amount_fen'])}")
        fields = [('planned_balance_fen', '仅已知计划'), ('baseline_balance_fen', '基准估计'),
                  ('scenario_balance_fen', '假设情景')]
        if (d.get('spending_model') or {}).get('has_spending_range'):
            fields.extend([('historical_low_balance_fen', '历史高支出'), ('historical_high_balance_fen', '历史低支出')])
        card['charts'] = [chart('未来可用现金 · 估计', 'line', [
            {'name': label, 'points': [{'label': p['date'], 'value_fen': p[key]} for p in d['timeline']]}
            for key, label in fields])]
        card['rows']=[row(r['label'],when(r['at']),{'subscription_plan':'订阅计划','scheduled_transfer':'已安排转账','salary_estimate':'工资估计','recurring_estimate':'历史模式估计','recurring_plan':'本人周期计划','scenario':'临时假设'}[r['source']]+(' · 情景中排除' if r['excluded_in_scenario'] else ''),[metric('收支金额',r['amount_fen'])]) for r in d['events']]
        card['total']=d.get('events_total',len(d['events']));card['has_more']=bool(d.get('events_has_more'))
        summary = ['从当前可用现金起算。']
        if d.get('spending_baselines') == []:
            summary.append('近期消费样本不足，基准未计入日常消费。')
        model = d.get('spending_model')
        if model and model['method'] != 'insufficient':
            summary.append(f"日常消费采用{model['label']}，依据{model['purchase_count']}笔消费。")
            if model['test_periods']:
                summary.append(f"按当前分类和周期设置回测{model['test_periods']}个{model['horizon_days']}天窗口，校准前累计消费平均绝对误差为{yuan(model['model_mae_fen'])}，历史日均法为{yuan(model['mean_mae_fen'])}。")
            else:
                summary.append('当前预测天数的历史回测样本不足。')
        if not (scenario.get('extra_daily_spending_fen') or any(r['percent'] > 0 for r in scenario['reductions']) or scenario['excluded_subscription_ids'] or scenario.get('one_off_events')):
            summary.append('本次没有设置情景调整，假设情景沿用基准。')
        card['summary']=''.join(summary)
        card['notices'].append('预测不代表实际到账或扣款；情景差额不表示已节省。缺失项目不表示未来为零。')
    if not card['summary']:
        count=card['total'] if card['total'] is not None else len(card['rows'])
        card['summary']=f'本次查询返回 {len(card["rows"])} 项，范围内共 {count} 项。'
    if not card['rows'] and not card['charts']:
        card['notices'].append('本次范围内暂无匹配记录，不代表其他范围也没有。')
    return card


def build_cards(reply, request_id):
    from ..ai.grounding import evidence_for
    cards=[]
    for index,item in enumerate(reply.get('tool_calls',[])):
        if item.get('name') not in TOOLS or not requested(item):continue
        evidence=evidence_for(index,item)
        if not evidence or evidence.outcome!='success':continue
        try:
            card=build(item,evidence,request_id)
            card['position']=index
            card['result_id']='BR-'+hashlib.sha256((request_id+evidence.content_hash).encode()).hexdigest()[:32]
            cards.append(BillResultCard.model_validate(card).model_dump(mode='json'))
        except (KeyError,TypeError,ValueError,ValidationError):
            logger.warning('Bill result presentation unavailable tool=%s',item.get('name'))
    return cards


async def save(db,user_id,session_id,request_id,reply):
    await owned(db,user_id,session_id)
    if not request_id:return []
    cards=build_cards(reply,request_id)
    captured_at=datetime.now(timezone.utc)
    for card in cards:
        # Scope identity participates in the key; identical requests in other
        # conversations/users can never overwrite or expose another snapshot.
        key='BR-'+hashlib.sha256((user_id+':'+session_id+':'+card['result_id']).encode()).hexdigest()[:32]
        stored=await db.get(Snapshot,key)
        if stored:
            card.update(_restored(json.loads(conversations._decrypt(stored.payload_ciphertext))) or {})
            continue
        card['result_id']=key
        db.add(Snapshot(result_id=key,user_id=user_id,session_id=session_id,request_id=request_id,created_at=captured_at,
            payload_ciphertext=conversations._encrypt(json.dumps(card,ensure_ascii=False))))
    await db.flush()
    return cards


def _restored(card):
    """Older snapshots also hold kinds that are no longer shown and a retired field."""
    if card.get('kind') not in KINDS:
        return None
    card.pop('compact_reply', None)
    if card['kind']=='analysis':
        card['rows']=[]
        card['notices']=[n for n in card.get('notices',[]) if n!='当前展示主要变化商户，完整变化依据可在账单工作台查看。']
    return BillResultCard.model_validate(card).model_dump(mode='json')


async def cards(db, user_id, session_id, request_id=None):
    await owned(db, user_id, session_id)
    query = select(Snapshot).where(Snapshot.user_id == user_id, Snapshot.session_id == session_id)
    if request_id is not None:
        query = query.where(Snapshot.request_id == request_id)
    rows = (await db.scalars(query.order_by(Snapshot.created_at, Snapshot.result_id))).all()
    decoded=[(row.created_at,card) for row in rows
             if (card:=_restored(json.loads(conversations._decrypt(row.payload_ciphertext))))]
    return [card for _,card in sorted(decoded,key=lambda pair:(pair[0],pair[1]['position'],pair[1]['result_id']))]
