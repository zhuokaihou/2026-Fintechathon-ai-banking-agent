import {focusWorkspaceTarget} from '../../utils/workspaceFocus';
import Modal from '../Modal';
import WorkspaceTabs from '../WorkspaceTabs';
import { beijingTime } from '../../utils/time';
import { useCallback, useEffect, useState } from 'react';
import * as flowerShop from '../../services/flowerShop';
import * as cakeShop from '../../services/cakeShop';
import Calendar, { type CalendarProps } from '../Calendar';
import type { NovaPageContext } from '../../services/nova';
import './styles.css';
import { formatYuan } from '../../utils/money';
import { useManualPrefill } from '../../services/manualPrefill';

const services = [['calendar', '日历'], ['flower', '花店'], ['cake', '蛋糕店']] as const;
type ServiceTab = typeof services[number][0];

interface Props {
  requestedTab?: { tab: ServiceTab };
  revision: number;
  /** 日历中定时任务所需的银行账户与回调。 */
  calendar: Omit<CalendarProps, 'revision' | 'onContextChange'>;
  onContextChange?: (context: NovaPageContext) => void;
  onGoBank: (paymentRequestId?: string, accountId?: string) => void;
}

const newId = () => crypto.randomUUID?.() ?? `shop-${Date.now()}-${Math.random()}`;

const errorMessage = (error: unknown) => {
  const detail = (error as {
    response?: { data?: { detail?: string | { message?: string } } };
  })?.response?.data?.detail;
  if (typeof detail === 'string') return detail;
  if (detail?.message) return detail.message;
  return error instanceof Error ? error.message : '商店服务暂时不可用';
};

const statusText: Record<flowerShop.FlowerOrder['status'], string> = {
  PENDING_PAYMENT: '等待银行付款',
  COMPLETED: '交易完成',
  PAYMENT_CLOSED: '付款已关闭',
  REFUNDED: '已退款',
  PARTIALLY_REFUNDED: '部分退款',
};

export default function ThirdPartyServices({ revision, onGoBank, onContextChange, requestedTab, calendar }: Props) {
  const [tab, setTab] = useState<ServiceTab>(requestedTab?.tab ?? 'calendar');
  useEffect(()=>{if(requestedTab)setTab(requestedTab.tab);},[requestedTab]);
  useEffect(() => {
    if (tab !== 'calendar') onContextChange?.({ version: 1, page: 'thirdParty', shop: { shop: tab } });
  }, [tab, onContextChange]);
  return <section className="third-party">
    <WorkspaceTabs id="services" label="生活服务" items={services} value={tab} onChange={setTab} />
    {services.map(([service]) => (
      <div key={service} role="tabpanel" id={'services-panel-' + service}
        aria-labelledby={'services-tab-' + service} hidden={tab !== service}>
        {tab === service && (service === 'calendar'
          ? <Calendar revision={revision} onContextChange={onContextChange} {...calendar} />
          : <Storefront shopType={service} revision={revision} onGoBank={onGoBank} onContextChange={onContextChange} />)}
      </div>
    ))}
  </section>;
}

function Storefront({ revision, onGoBank, shopType, onContextChange }: Pick<Props, 'revision' | 'onGoBank' | 'onContextChange'> & { shopType: 'flower' | 'cake' }) {
  const shop = shopType === 'cake' ? cakeShop : flowerShop;
  const category = shopType === 'cake' ? '蛋糕' : '鲜花';
  const shopName = shopType === 'cake' ? '甜时光蛋糕店' : '花语鲜花店';
  const [products, setProducts] = useState<flowerShop.FlowerProduct[]>([]);
  const [orders, setOrders] = useState<flowerShop.FlowerOrder[]>([]);
  const [quantities, setQuantities] = useState<Record<string, number>>({});
  const [pendingProduct, setPendingProduct] = useState<flowerShop.FlowerProduct | null>(null);
  const [pendingPaymentAccount,setPendingPaymentAccount]=useState<string>();
  const [idempotencyKey, setIdempotencyKey] = useState('');
  const [isLoading, setIsLoading] = useState(true);
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [notice, setNotice] = useState('');
  const [focusedOrder, setFocusedOrder] = useState<string>();
  const [paymentAccountByOrder,setPaymentAccountByOrder]=useState<Record<string,string>>({});
  const [selected, setSelected] = useState<{ type: 'product' | 'order'; id: string } | null>(null);
  useEffect(() => {
    const valid = selected && (selected.type === 'product' ? products.some(p => p.product_id === selected.id) : orders.some(o => o.order_id === selected.id));
    onContextChange?.({ version: 1, page: 'thirdParty', shop: {
      shop: shopType,
      ...(valid && selected ? { selected: { ...selected, ...(selected.type === 'product' ? { quantity: quantities[selected.id] || 1 } : {}) } } : {}),
    } });
  }, [selected, products, orders, quantities, shopType, onContextChange]);

  const load = useCallback(async () => {
    try {
      const [productItems, orderItems] = await Promise.all([
        shop.products(),
        shop.orders(),
      ]);
      setProducts(productItems);
      setOrders(orderItems);
      setQuantities(current => {
        const next = { ...current };
        productItems.forEach(product => { next[product.product_id] ??= 1; });
        return next;
      });
    } catch (error) {
      setNotice(errorMessage(error));
    } finally {
      setIsLoading(false);
    }
  }, [shop]);

  useEffect(() => { load(); }, [load, revision]);
  useEffect(() => {
    if (!orders.some(order => order.status === 'PENDING_PAYMENT')) return;
    const timer = window.setInterval(load, 4000);
    return () => window.clearInterval(timer);
  }, [load, orders]);

  const openConfirmation = (product: flowerShop.FlowerProduct) => {
    setPendingProduct(product);
    setPendingPaymentAccount(undefined);
    setIdempotencyKey(newId());
    setNotice('');
  };

  useEffect(() => {
    if (!focusedOrder) return;
    const row = document.getElementById('shop-order-' + focusedOrder);
    if(focusWorkspaceTarget(row))setFocusedOrder(undefined);
  }, [focusedOrder,orders]);

  // 人工接管：带入 NOVA 中选好的商品与数量，在本店原下单确认中继续；已下单则定位该订单。
  useManualPrefill(['shop'], ({ draft, task }) => {
    const card=task as Partial<import('../../services/nova').NovaChatShopTask>;
    const fields=card.card?.fields;
    if ((fields?.shop ?? task.shop ?? draft.shop) !== shopType) return false;
    const order=card.order;
    if (order) {
      if (orders.some(item => item.order_id === order.order_id)) {
        setSelected({ type: 'order', id: order.order_id });
        setFocusedOrder(order.order_id);
        const account=fields?.payment_account_id;
        if(account)setPaymentAccountByOrder(current=>({...current,[order.order_id]:account}));
      } else setNotice('此订单当前不可用。');
      return;
    }
    const product = products.find(item => item.product_id === (draft.productId??fields?.product_id??card.prefill?.product_id));
    if (!product) { setNotice('此商品当前不可用。'); return; }
    const quantity = Math.min(20, Math.max(1, Number(draft.quantity??fields?.quantity??card.prefill?.quantity) || 1));
    setQuantities(current => ({ ...current, [product.product_id]: quantity }));
    setSelected({ type: 'product', id: product.product_id });
    openConfirmation(product);
    setPendingPaymentAccount(fields?.payment_account_id??undefined);
  }, !isLoading);

  const submitOrder = async () => {
    if (!pendingProduct || !idempotencyKey || isSubmitting) return;
    setIsSubmitting(true);
    try {
      const created = await shop.createOrder({
        product_id: pendingProduct.product_id,
        quantity: quantities[pendingProduct.product_id] || 1,
        idempotency_key: idempotencyKey,
      });
      setOrders(current => [created, ...current.filter(item => item.order_id !== created.order_id)]);
      if(pendingPaymentAccount)setPaymentAccountByOrder(current=>({...current,[created.order_id]:pendingPaymentAccount}));
      setPendingProduct(null);
      setIdempotencyKey('');
      setNotice(`订单已创建，等待银行付款。`);
    } catch (error) {
      setNotice(errorMessage(error));
    } finally {
      setIsSubmitting(false);
    }
  };

  const latestPending = orders.find(order => order.status === 'PENDING_PAYMENT');

  return <section className={`storefront ${shopType}-shop`}>
    {notice && <div className="third-party-notice">
      <span>{notice}</span>
      {latestPending?.payment_request_id &&
        <button onClick={() => onGoBank(latestPending.payment_request_id,paymentAccountByOrder[latestPending.order_id])}>前往银行确认</button>}
    </div>}

      <div className="flower-hero card">
        <div>
          <p className="eyebrow">{shopName}</p>
          <h2>{shopType === 'cake' ? '让每个重要时刻，都多一点甜' : '把心意送到重要的人身边'}</h2>
          <p>选择{category}并提交订单。{shopName}会通过银行向您发起一次性收款申请。</p>
        </div>
        <div className="flower-hero-mark" aria-hidden="true">{shopType === 'cake' ? 'CAKE' : 'FLOWER'}</div>
      </div>

      {isLoading ? <div className="card"><p>正在加载{shopName}…</p></div> :
        <div className="flower-products">
          {products.map(product => {
            const quantity = quantities[product.product_id] || 1;
            return <article className="flower-product card" key={product.product_id}>
              <div className={`flower-art ${product.image_key}`} aria-hidden="true">
                <span>{({ rose: 'ROSE', sunflower: 'SUN', premium: 'GIFT', strawberry: 'BERRY', chocolate: 'COCOA', celebration: 'PARTY' } as Record<string, string>)[product.image_key] || 'GIFT'}</span>
              </div>
              <div className="flower-product-body">
                <h2>{product.name}</h2>
                <p>{product.description}</p>
                <strong>{formatYuan(product.price)}</strong>
                <label>数量
                  <select value={quantity} onChange={event => setQuantities(current => ({
                    ...current,
                    [product.product_id]: Number(event.target.value),
                  }))}>
                    {Array.from({length:20},(_,index)=>index+1).map(value => <option key={value} value={value}>{value}</option>)}
                  </select>
                </label>
                <button onClick={() => openConfirmation(product)}>购买{category}</button>
              </div>
            </article>;
          })}
        </div>}

      <section className="card flower-orders">
        <div className="section-heading">
          <div><h2>我的{category}订单</h2></div>
          <button className="secondary" onClick={load}>刷新状态</button>
        </div>
        {orders.length === 0 ? <p className="hint">还没有{category}订单。</p> :
          <ul>
            {orders.map(order => <li key={order.order_id} id={'shop-order-' + order.order_id} tabIndex={-1}>
              <div>
                <strong>{order.product_name} × {order.quantity}</strong>
                <small>{beijingTime(order.created_at)}</small>
              </div>
              <div className="order-summary">
                <strong>{formatYuan(order.total)}</strong>
                <span className={`order-status ${order.status.toLowerCase()}`}>
                  {statusText[order.status]}
                </span>
                {order.status === 'PENDING_PAYMENT' && order.payment_request_id &&
                  <button onClick={() => onGoBank(order.payment_request_id,paymentAccountByOrder[order.order_id])}>前往付款</button>}
              </div>
            </li>)}
          </ul>}
      </section>

    {pendingProduct && <Modal scope="third-party" className="flower-modal" role="dialog" aria-modal="true" aria-label={`确认${category}订单`}
      onDismiss={() => setPendingProduct(null)} dismissDisabled={isSubmitting}>
      <section className="card confirmation-summary">
        <ConfirmationHeading title={pendingProduct.name} label="订单确认"
          amount={formatYuan(pendingProduct.price * (quantities[pendingProduct.product_id] || 1))} amountLabel="订单总额" />
        <ConfirmationFields fields={[
          { label: '单价', value: formatYuan(pendingProduct.price) },
          { label: '数量', value: quantities[pendingProduct.product_id] || 1 },
        ]} />
        <p className="confirmation-meta">下单后，请前往银行付款。</p>
        <div className="confirmation-actions">
          <button className="secondary" disabled={isSubmitting} onClick={() => setPendingProduct(null)}>返回</button>
          <button disabled={isSubmitting} onClick={submitOrder}>{isSubmitting ? '正在提交…' : '提交订单'}</button>
        </div>
      </section>
    </Modal>}
  </section>;
}
import { ConfirmationFields, ConfirmationHeading } from '../ConfirmationSummary';
