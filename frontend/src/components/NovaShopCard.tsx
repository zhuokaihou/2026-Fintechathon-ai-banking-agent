import {requestFeedback} from '../utils/requestFeedback';
import { useEffect, useState, type FormEvent } from 'react';
import { captureActiveSession } from '../utils/sessionAuthentication';
import * as bank from '../services/bank';
import * as cakeShop from '../services/cakeShop';
import * as flowerShop from '../services/flowerShop';
import { cancelNovaTaskCard, changeNovaTaskCard, type NovaCardChanges, type NovaChatShopTask } from '../services/nova';
import { trackCardSave } from './NovaTaskPresentation';
import { useCardAutosave } from './useCardAutosave';
import { SecondFactor } from './SecondFactor';
import { formatFen } from '../utils/money';
import TransferConfirmation, { transferReviewStatus } from './TransferConfirmation';
import { ConfirmationFields, ConfirmationHeading } from './ConfirmationSummary';

type ShopKey = 'flower' | 'cake';
const SHOP_API = { flower: flowerShop, cake: cakeShop };
const SHOP_NAMES: Record<ShopKey, string> = { flower: '鲜花店', cake: '蛋糕店' };
const ORDER_STATUS: Record<string, string> = {
  PENDING_PAYMENT: '等待本人付款', COMPLETED: '付款成功', PAYMENT_CLOSED: '付款已关闭',
  REFUNDED: '已退款', PARTIALLY_REFUNDED: '部分退款',
};
const yuan = (fen: number) => formatFen(fen);
const newId = () => crypto.randomUUID?.() ?? `id-${Date.now()}-${Math.random()}`;
const errorText=requestFeedback;

/** NOVA 的店铺订单卡：字段、商品目录与付款账户都来自统一任务卡视图 task.card，本人与 NOVA 改的是同一张卡。
 *  提交订单与 NOVA 提交走同一个服务端处理器；付款由本人在卡片中确认并验证。 */
export default function NovaShopCard({ task, sessionId, disabled, onUpdated, onActivity }: {
  task: NovaChatShopTask; sessionId: string; disabled: boolean;
  onUpdated: (tasks: NovaChatShopTask[]) => void; onActivity?: () => void;
}) {
  const card = task.card;
  const fields = card?.fields;
  const initial = { shop: (fields?.shop ?? '') as ShopKey | '', productId: fields?.product_id ?? '',
    quantity: fields?.quantity ? String(fields.quantity) : '' };
  const [shop, setShop] = useState<ShopKey | ''>(initial.shop);
  const [productId, setProductId] = useState(initial.productId);
  const [quantity, setQuantity] = useState(initial.quantity);
  const [order, setOrder] = useState(task.order ?? null);
  const accountId = fields?.payment_account_id ?? '';
  const [request, setRequest] = useState<bank.PaymentRequest | null>(null);
  const [payment, setPayment] = useState<bank.TaskSnapshot | null>(null);
  const [factor, setFactor] = useState<bank.SecondFactor | null>(null);
  const [code, setCode] = useState('');
  useEffect(()=>{const clear=()=>setCode('');window.addEventListener('nova-clear-verification',clear);return()=>window.removeEventListener('nova-clear-verification',clear);},[]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(task.notice ?? '');

  useEffect(() => { setOrder(task.order ?? null); }, [task.order?.order_id, task.order?.status]);
  // 待付款订单读取银行付款申请，付款以银行状态为准。
  useEffect(() => {
    if (!order?.payment_request_id || order.status !== 'PENDING_PAYMENT') return;
    let live = true;
    bank.paymentRequests().then(items => { if (live) setRequest(items.find(item => item.payment_request_id === order.payment_request_id) ?? null); })
      .catch(err => { if (live) setError(errorText(err)); });
    return () => { live = false; };
  }, [order?.payment_request_id, order?.status]);

  const off = busy || disabled;
  // 商品目录只用卡片上的选项；换了店铺但尚未保存时，按卡上该店铺的选项显示（保存后服务端给出新目录）。
  const products = shop && shop === fields?.shop ? card?.options.products ?? [] : [];
  const product = products.find(item => item.option_id === productId);
  const count = Number(quantity);
  const validCount = Number.isInteger(count) && count >= 1 && count <= 20;

  const act = async (step: (isCurrent: () => boolean) => Promise<void>) => {
    const isCurrent = captureActiveSession();
    if (off || !isCurrent()) return;
    setBusy(true); setError('');
    try { await step(isCurrent); }
    catch (err) { if (isCurrent()) { setError(errorText(err)); setCode(''); } }
    finally { setBusy(false); }
  };
  const refreshOrder = async () => {
    if (!order || !task.shop) return;
    const latest = await SHOP_API[task.shop].order(order.order_id);
    setOrder({ ...order, status: latest.status });
  };
  /** 店铺、商品、数量改完即写回卡片（下拉框变化时、数量离开输入框时）；“提交订单”才按卡上内容下单。 */
  const editor = useCardAutosave<typeof initial, NovaCardChanges>({
    resetKey: task.entry_id, version: card?.version, initial, values: { shop, productId, quantity },
    setters: { shop: setShop, productId: setProductId, quantity: setQuantity },
    enabled: !disabled && !!card && !order,
    build: (next, saved) => {
      const set: Record<string, unknown> = {}, clear: string[] = [];
      const shopChanged = !!next.shop && next.shop !== saved.shop;
      if (shopChanged) set.shop = next.shop;
      if (next.productId !== saved.productId) {
        if (next.productId) set.product_id = next.productId; else if (!shopChanged) clear.push('product_id');
      }
      if (next.quantity !== saved.quantity) {
        const value = Number(next.quantity);
        if (!next.quantity) clear.push('quantity');
        else if (!Number.isInteger(value) || value < 1 || value > 20) return '数量需为 1-20 的整数';
        else set.quantity = value;
      }
      return Object.keys(set).length || clear.length
        ? { ...(Object.keys(set).length ? { set } : {}), ...(clear.length ? { clear } : {}) } : null;
    },
    save: async (changes, version) => {
      const result = await changeNovaTaskCard(sessionId, 'shop', task.entry_id, version, changes);
      onUpdated(result.shop_tasks ?? []);
      return result.card?.version;
    },
  });
  /** 先写回尚未保存的改动，再按卡上内容提交订单。 */
  const save = (submit: boolean) => act(async isCurrent => {
    if (!card) return;
    const version = await editor.persist() ?? card.version;
    if (!submit || !isCurrent()) return;
    const result = await changeNovaTaskCard(sessionId, 'shop', task.entry_id, version, { submit: true } as never);
    if (isCurrent()) onUpdated(result.shop_tasks ?? []);
  });
  const changeShop = (value: ShopKey) => {
    setShop(value); setProductId('');
    editor.autosave({ shop: value, productId: '' });
  };
  const changePayer = (value: string) => act(async () => {
    if (!card) return;
    const result = await trackCardSave(changeNovaTaskCard(sessionId, 'shop', task.entry_id, card.version, { set: { payment_account_id: value } }));
    onUpdated(result.shop_tasks ?? []);
  });
  const submitOrder = (event: FormEvent) => {
    event.preventDefault();
    if (!shop || !product || !validCount) return;
    void save(true);
  };
  const showPayment = async (next: bank.TaskSnapshot, isCurrent: () => boolean) => {
    if (!isCurrent()) return;
    setPayment(next); setCode('');
    if (next.phase === 'FINISHED') {
      await refreshOrder();
      if (isCurrent()) onActivity?.();
    }
  };
  const startPayment = () => act(async isCurrent => {
    if (!request || !accountId) return;
    const next = await bank.acceptPaymentRequest(request, accountId);
    if (isCurrent()) setPayment(next);
  });
  const advancePayment = (action: 'confirm' | 'verify' | 'accept' | 'reconcile') => act(async isCurrent => {
    if (!payment) return;
    try {
      const latest = await bank.getTask(payment.task_id);
      if (!isCurrent()) return;
      const changed = latest.state_version !== payment.state_version || latest.plan_version !== payment.plan_version;
      if (!latest.allowed_actions.includes(action) || (action !== 'reconcile' && changed)) {
        await showPayment(latest, isCurrent);
        if (isCurrent() && changed && latest.phase !== 'FINISHED') setError('付款计划已更新，请重新核对。');
        return;
      }
      let next;
      if (action === 'verify') {
        if (!factor || code.length !== 6) return;
        next = await bank.verifyTask(latest, newId(), code, factor);
      } else {
        const transition = { confirm: bank.confirmTask, accept: bank.acceptTask, reconcile: bank.reconcileTask };
        next = await transition[action](latest, newId());
      }
      if (!isCurrent()) return;
      if (action === 'verify') setCode('');
      if ((action === 'confirm' || action === 'verify') && next.allowed_actions.includes('accept')) {
        setPayment(next);
        next = await bank.acceptTask(next, newId());
      }
      await showPayment(next, isCurrent);
    } catch (failure) {
      if (isCurrent()) {
        const latest = await bank.getTask(payment.task_id).catch(() => null);
        if (latest) await showPayment(latest, isCurrent).catch(() => {});
      }
      throw failure;
    }
  });
  const cancelPayment = () => act(async () => { setPayment(await bank.cancelTask(payment!, newId())); });
  const declineOrder = () => act(async () => {
    if (!request) return;
    await bank.rejectPaymentRequest(request); setRequest(null); await refreshOrder();
  });
  const dismiss = () => act(async () => {
    onUpdated((await cancelNovaTaskCard(sessionId, 'shop', task.entry_id, card?.version ?? 0)).shop_tasks ?? []);
  });

  const allowed = payment?.allowed_actions ?? [];
  const shopName = (task.shop && SHOP_NAMES[task.shop]) || (shop && SHOP_NAMES[shop]) || '店铺';
  const budget = card?.payment_budget;
  const total = order?.total_fen ?? (product && validCount ? product.price_fen * count : 0);
  const blockedByBudget = !!budget && (budget.status !== 'active' || total > budget.remaining_fen);
  return <article className="card nova-transfer-card nova-shop-card" aria-label="店铺订单">
    <div className="nova-transfer-card-head"><div>
      <strong>{order ? `${shopName}订单 · ${order.product_name} × ${order.quantity}` : `${shopName}下单`}</strong>
      <small>{order ? ORDER_STATUS[order.status] ?? order.status : '填写后提交订单 · 尚未下单'}</small>
    </div></div>
    {budget && (!order || order.status === 'PENDING_PAYMENT') && <p className={blockedByBudget ? 'error' : 'hint'} role="status">
      {budget.status === 'active'
        ? `任务剩余预算 ${yuan(budget.remaining_fen)}${blockedByBudget ? '，请调整商品或数量。' : '，付款从锁定账户支出。'}`
        : '此任务的锁定资金不可用。'}
    </p>}

    {!order && <form className="nova-collection-form" onSubmit={submitOrder}>
      {!task.shop && <label>店铺<select value={shop} disabled={off} onChange={e => changeShop(e.target.value as ShopKey)}>
        <option value="">请选择店铺</option><option value="flower">鲜花店</option><option value="cake">蛋糕店</option></select></label>}
      <label>商品<select value={productId} disabled={off || !shop} onChange={e => { setProductId(e.target.value); editor.autosave({ productId: e.target.value }); }}>
        <option value="">{shop ? '请选择商品' : '请先选择店铺'}</option>
        {products.map(item => <option key={item.option_id} value={item.option_id}>{item.label} · {yuan(item.price_fen)}</option>)}</select></label>
      {product && <p className="hint">{product.description}</p>}
      <label>数量（1-20）<input type="number" min={1} max={20} step={1} value={quantity} disabled={off} placeholder="请输入数量" onChange={e => setQuantity(e.target.value)} onBlur={() => editor.autosave()} /></label>
      {product && validCount && <p>合计 <strong>{yuan(product.price_fen * count)}</strong></p>}
      <p className="hint">下单后，请在此卡片确认付款。</p>
      <div className="nova-transfer-actions">
        <button type="button" className="secondary" disabled={off} onClick={() => void dismiss()}>不购买</button>
        <button type="submit" disabled={off || !product || !validCount || blockedByBudget}>{busy ? '正在提交…' : '提交订单'}</button>
      </div>
    </form>}

    {order && <>
      <section className="confirmation-summary" aria-label="订单信息">
        <ConfirmationHeading title={order.product_name} amount={yuan(order.total_fen)} amountLabel="订单总额" />
        <ConfirmationFields fields={[{ label: '单价', value: yuan(order.unit_price_fen) }, { label: '数量', value: order.quantity }]} />
      </section>
      {order.status === 'PENDING_PAYMENT' && !payment && request && ['PENDING', 'ACCEPTED'].includes(request.status) && <div className="nova-transfer-review">
        <label>付款账户<select value={accountId} disabled={off || !card?.payment_editable} onChange={e => void changePayer(e.target.value)}>
          {(card?.options.payment_accounts ?? []).map(a => <option key={a.option_id} value={a.option_id}>
            {a.label}{a.available_fen !== null ? ` · 可用 ${yuan(a.available_fen)}` : ''}</option>)}</select></label>
        <p className="hint">收款方：{request.requester_name}。请在下一步核对付款信息。</p>
        <div className="nova-transfer-actions">
          <button type="button" className="secondary" disabled={off} onClick={() => void declineOrder()}>不付款</button>
          <button type="button" disabled={off || !accountId || blockedByBudget} onClick={() => void startPayment()}>{busy ? '正在生成…' : '去付款'}</button>
        </div>
      </div>}
      {payment && payment.phase !== 'FINISHED' && <div className="confirmation-summary">
        {transferReviewStatus(payment) && <p className="confirmation-meta">{transferReviewStatus(payment)}</p>}
        {payment.confirmation_card ? <TransferConfirmation task={payment} payment /> :
          <ConfirmationHeading title={request?.requester_name || '订单付款'} amount={yuan(payment.operation.amount_fen)} amountLabel="付款金额" />}
        {allowed.includes('verify') && <div className="nova-transfer-verify">
          <SecondFactor purpose="transfer" referenceId={payment.task_id} factor={factor} onChange={setFactor} onCode={setCode} disabled={off} />
          <input inputMode="numeric" maxLength={6} value={code} placeholder="6 位验证码" disabled={off}
            onChange={e => setCode(e.target.value.replace(/\D/g, '').slice(0, 6))} />
        </div>}
        <div className="nova-transfer-actions">
          {allowed.includes('cancel') && <button type="button" className="secondary" disabled={off} onClick={() => void cancelPayment()}>取消付款</button>}
          {allowed.includes('confirm') && <button type="button" disabled={off} onClick={() => void advancePayment('confirm')}>{busy ? '处理中…' : '确认付款'}</button>}
          {allowed.includes('verify') && <button type="button" disabled={off || !factor || code.length !== 6} onClick={() => void advancePayment('verify')}>{busy ? '验证中…' : '提交验证'}</button>}
          {allowed.includes('accept') && <button type="button" disabled={off} onClick={() => void advancePayment('accept')}>继续提交付款</button>}
          {allowed.includes('reconcile') && <button type="button" className="secondary" disabled={off} onClick={() => void advancePayment('reconcile')}>核对银行结果</button>}
        </div>
      </div>}
      {payment?.phase === 'FINISHED' && <p>{payment.message}</p>}
    </>}
    {editor.saving && <p className="hint" role="status">正在保存到卡片…</p>}
    {editor.error && <p className="error" role="alert">{editor.error}</p>}
    {error && <p className={order ? 'error' : 'hint'} role="alert">{error}</p>}
  </article>;
}
