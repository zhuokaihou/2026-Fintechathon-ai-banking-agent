import type {NovaBillAction} from './services/nova';
import WorkspaceScrollbar from './components/WorkspaceScrollbar';
import ContentBoundary from './components/ContentBoundary';
import {focusWorkspaceTarget} from './utils/workspaceFocus';
import Modal from './components/Modal';
import TransferTiming from './components/TransferTiming';
import type {BillResultTarget} from './services/nova';
import {offerManualPrefill,useManualPrefill,type ManualPrefill} from './services/manualPrefill';
import { FormEvent, useCallback, lazy, Suspense, useEffect, useRef, useState } from 'react';
import * as bank from './services/bank';
import {manualDrafts} from './services/wealthManualDraft';
import {post as wealthPost} from './services/wealth';
import {AUTHENTICATION_EXPIRED_EVENT,authenticationExpiredMessage,beginSignOut,captureActiveSession,finishSignOut} from './utils/sessionAuthentication';
import BeijingClock from './components/BeijingClock';
import SecurityNotice from './components/SecurityNotice';
import GlobalNotice from './components/GlobalNotice';
import TransferContacts, { type TransferChoice } from './components/TransferContacts';
import ContactManager from './components/ContactManager';
import AddContactForm from './components/AddContactForm';
import AssetSummaryCard from './components/AssetSummary';
import {useAssetSummary} from './components/AssetSummary/useAssetSummary';
import { AccountMenu, ToolbarIcon } from './components/ToolbarControls';
import NovaChat from './components/NovaChat';
import LoginPage from './components/LoginPage';
import { NOVA_ORB_BODY_RATIO } from './components/NovaMascot';
import FinancialOverview from './components/FinancialOverview';
import WorkspaceTabs from './components/WorkspaceTabs';
import './homeWorkspace.css';
import './subscriptions.css';
import SubscriptionWorkspace, { SubscriptionConfirmation } from './components/SubscriptionWorkspace';
import './cards.css';
import './transfers.css';
import {flushSync} from 'react-dom';
import type { NovaPageContext, NovaPromptRequest } from './services/nova';
import { CONTACTS_CHANGED_EVENT } from './services/nova';
import VerificationDialog from './components/SecondFactor/VerificationDialog';
import TransferConfirmation, { transferReviewStatus } from './components/TransferConfirmation';
import { ConfirmationFields, ConfirmationHeading } from './components/ConfirmationSummary';
import SubscriptionCancellationConfirmation from './components/SubscriptionCancellationConfirmation';
import { beijingTime, fromBeijingInput } from './utils/time';
import { counterpartyLabel } from './utils/customerLabels';
import { formatFen, formatYuan, maskCard } from './utils/money';
import { canPayTransfer } from './utils/accountType';
import { isOutgoing, transactionStatus, transactionTypeLabel } from './utils/transactionLabels';

const Audit = lazy(() => import('./components/Audit'));
const BillAnalysis = lazy(() => import('./components/BillAnalysis'));
const Wealth = lazy(() => import('./components/Wealth'));
const PortfolioConsumerPreview = import.meta.env.DEV ? lazy(() => import('./components/Wealth/PortfolioConsumerPreview')) : null;
const wealthConsumerPreviewEnabled = import.meta.env.DEV && new URLSearchParams(window.location.search).get('wealth-dev') === '1';
const CardManagement = lazy(() => import('./components/CardManagement'));
const ThirdPartyServices = lazy(() => import('./components/ThirdPartyServices'));
const MerchantDashboard = lazy(() => import('./components/MerchantDashboard'));

function WorkspaceUnavailable() {
  return <section className="card">
    <p role="alert">此工作台暂时无法打开。</p>
    <button type="button" className="secondary" onClick={() => window.location.reload()}>刷新页面</button>
  </section>;
}

function positionAuthMask(app: HTMLElement) {
  const width = document.documentElement.clientWidth, height = window.innerHeight;
  const orb = app.querySelector('.nova-global-orb[data-ready="true"]')?.getBoundingClientRect();
  const x = orb ? orb.left + orb.width / 2 : width / 2;
  const y = orb ? orb.top + orb.height / 2 : height / 2;
  const near = orb ? orb.width * NOVA_ORB_BODY_RATIO : 0;
  const far = Math.hypot(Math.max(x, width - x), Math.max(y, height - y)) + 48;

  app.querySelectorAll<HTMLElement>(':scope > :not(.nova-global-orb)').forEach(surface => {
    const bounds = surface.getBoundingClientRect();
    surface.style.setProperty('--nova-auth-x', `${x - bounds.left}px`);
    surface.style.setProperty('--nova-auth-y', `${y - bounds.top}px`);
    surface.style.setProperty('--nova-auth-near', `${near}px`);
    surface.style.setProperty('--nova-auth-far', `${far}px`);
  });
}

function waitForAuthMask(app: HTMLElement) {
  const surface = app.querySelector(':scope > :not(.nova-global-orb)');
  const animation = surface?.getAnimations().find(item =>
    'animationName' in item && item.animationName === 'nova-auth-iris');
  return new Promise<void>(resolve => {
    const finish = () => { window.clearTimeout(fallback); resolve(); };
    const fallback = window.setTimeout(finish, animation ? 455 : 375);
    void animation?.finished.then(finish, finish);
  });
}

const newId = () => crypto.randomUUID?.() ?? `id-${Date.now()}-${Math.random()}`;
type BankingSection = 'home' | 'transfer' | 'insights' | 'cards' | 'subscriptions' | 'wealth' | 'audit';
const paymentRequestStatus: Record<bank.PaymentRequest['status'], string> = {
  PENDING: '待付款', ACCEPTED: '待确认付款', PAID: '已付款',
  REJECTED: '已拒绝', CANCELLED: '已取消', EXPIRED: '已过期',
};
const transferTabs = [['transfer', '转账'], ['collection', '发起收款'], ['requests', '收款申请'], ['contacts', '管理联系人']] as const;
type TransferTab = typeof transferTabs[number][0];

// 侧栏导航图标：只是彩色圆角方块里的白色线条，方块颜色仍由 data-destination 决定。
const NAV_ICONS: Record<BankingSection | 'services', string> = {
  home: 'M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z',
  transfer: 'M4 8h13l-4-4M20 16H7l4 4',
  insights: 'M5 20V10M12 20V4M19 20v-7',
  cards: 'M3 7a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2zM3 10h18',
  subscriptions: 'M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5',
  wealth: 'M12 3l8 9-8 9-8-9z',
  services: 'M5 8h14l-1 12H6zM9 8a3 3 0 0 1 6 0',
  audit: 'M8 6h12M8 12h12M8 18h12M4 6h.01M4 12h.01M4 18h.01',
};
const NavIcon = ({ d }: { d: string }) => <svg className="nav-icon" viewBox="0 0 24 24" aria-hidden="true"><path d={d} /></svg>;

function App() {
  const [showWealthPreview,setShowWealthPreview]=useState(wealthConsumerPreviewEnabled);
  const [user, setUser] = useState<bank.User | null>(() =>
    localStorage.getItem('token') ? JSON.parse(localStorage.getItem('bank-user') || 'null') : null
  );
  useEffect(()=>{window.dispatchEvent(new Event('nova-owner-change'));},[user?.user_id]);
  const [manualService,setManualService]=useState<{ tab: 'calendar' | 'flower' | 'cake' }>();
  const [scheduledFocus, setScheduledFocus] = useState<{ taskId: string }>();
  const [loginMode, setLoginMode] = useState<'login' | 'register'>('login');
  const [phone, setPhone] = useState('');
  const [name, setName] = useState('');
  const [password, setPassword] = useState('');
  const [accounts, setAccounts] = useState<bank.Account[]>([]);
  const [recipients, setRecipients] = useState<bank.Recipient[]>([]);
  const [transactions, setTransactions] = useState<bank.Transaction[]>([]);
  const activeBankUser = useRef(user?.user_id);
  activeBankUser.current = user?.user_id;
  const bankReadSequence = useRef(0);
  const [bankRevision, setBankRevision] = useState(0);
  const [novaPrompts, setNovaPrompts] = useState<NovaPromptRequest[]>([]);
  useEffect(() => { setNovaPrompts([]); }, [user?.user_id]);
  const [workspaceReady,setWorkspaceReady]=useState<string|null>(null);
  const [workspaceError,setWorkspaceError]=useState('');
  const [workspaceRetry,setWorkspaceRetry]=useState(0);
  const workspaceBoot=useRef<{owner:string;promise:Promise<unknown>}|null>(null);
  useEffect(()=>{
    let live=true;setWorkspaceReady(null);setWorkspaceError('');
    if(!user){workspaceBoot.current=null;return;}
    const owner=user.user_id;
    if(workspaceBoot.current?.owner!==owner){
      manualDrafts.clear();
      workspaceBoot.current={owner,promise:wealthPost('/workspace/reset',{})};
    }
    void workspaceBoot.current.promise.then(()=>{if(live)setWorkspaceReady(owner);}).catch(()=>{
      if(live)setWorkspaceError('新操作轮次尚未准备完成，请点击重试；已受理交易保持不变。');
    });
    return()=>{live=false;};
  },[user?.user_id,workspaceRetry]);
  const [paymentRequests, setPaymentRequests] = useState<bank.PaymentRequest[]>([]);
  const [subscriptions, setSubscriptions] = useState<bank.Subscription[]>([]);
  const activeSubscriptions = subscriptions.filter(item => item.status === 'ACTIVE');
  const [subscriptionError, setSubscriptionError] = useState<{ id: string; message: string } | null>(null);
  const [pendingSubscription, setPendingSubscription] = useState<bank.Subscription | null>(null);
  const [pendingChargeSubscription, setPendingChargeSubscription] = useState<bank.Subscription | null>(null);
  const [subscriptionCancellationToken, setSubscriptionCancellationToken] = useState('');
  const [subscriptionChargeId, setSubscriptionChargeId] = useState('');
  const [fromAccount, setFromAccount] = useState('');
  const [recipientName, setRecipientName] = useState('');
  const [recipientMode, setRecipientMode] = useState<'card' | 'phone'>('phone');
  const [recipientNumbers, setRecipientNumbers] = useState({ card: '', phone: '' });
  const [recipientAccountIds, setRecipientAccountIds] = useState({ card: '', phone: '' });
  const [recipientPanel, setRecipientPanel] = useState<'people' | 'settings' | null>(null);
  const [editingNote, setEditingNote] = useState<string | null>(null);
  const [editNoteCleared, setEditNoteCleared] = useState(false);
  const [amount, setAmount] = useState('');
  const [note, setNote] = useState('');
  const [paymentTask, setPaymentTask] = useState<{ taskId: string; requestId: string } | undefined>(() => {
    if (!user) return;
    const key = 'active-payment-request-' + user.user_id;
    try {
      const saved = JSON.parse(localStorage.getItem(key) || 'null');
      if (typeof saved?.requestId === 'string' && saved.taskId === localStorage.getItem('active-task-' + user.user_id)) return saved;
    } catch { localStorage.removeItem(key); }
  });
  const [handoffTransferId, setHandoffTransferId] = useState<string>();
  const [transferTab, setTransferTab] = useState<TransferTab>(paymentTask ? 'requests' : 'transfer');
  const [transferFocus, setTransferFocus] = useState<'form' | 'task' | 'request' | 'collection' | 'scheduled'>();
  const [transferMode, setTransferMode] = useState<'instant' | 'scheduled'>('instant');
  const [scheduledAt, setScheduledAt] = useState('');
  const [requestPayerIds, setRequestPayerIds] = useState<string[]>([]);
  const [requestAccountId, setRequestAccountId] = useState('');
  const [requestAmount, setRequestAmount] = useState('');
  const [requestNote, setRequestNote] = useState('');
  const [splitEqually, setSplitEqually] = useState(false);
  const [transferError, setTransferError] = useState('');
  const [requestError, setRequestError] = useState('');
  const [ledgerPage, setLedgerPage] = useState(0);
  const [notice, setNotice] = useState({ message: '', dismissed: false });
  const status = notice.message;
  const setStatus = useCallback((message: string) => setNotice({ message, dismissed: false }), []);
  const [activeTask, setActiveTask] = useState<bank.TaskSnapshot | null>(null);
  const [appView, setAppView] = useState<'banking' | 'thirdParty'>('banking');
  const [bankingSection, setBankingSection] = useState<BankingSection>(wealthConsumerPreviewEnabled ? 'wealth' : 'home');
  const prepareNovaLogout = useRef<(() => Promise<void>) | null>(null);
  const [agentOpen, setAgentOpen] = useState(() => window.matchMedia('(min-width: 1101px)').matches);
  const [agentExpanded, setAgentExpanded] = useState(!wealthConsumerPreviewEnabled);
  const [agentModeDirection, setAgentModeDirection] = useState<'expanding' | 'collapsing' | null>(null);
  const novaExpanded = agentOpen && agentExpanded;
  const workbenchCovered = novaExpanded && agentModeDirection !== 'expanding';
  const workbenchExpanding = novaExpanded && !workbenchCovered;
  const setWorkbenchInert = useCallback((element: HTMLDivElement | null) => {
    if (element) element.inert = workbenchExpanding;
  }, [workbenchExpanding]);
  const modeTarget = useRef<boolean>();
  const modeTimers = useRef<number[]>([]);
  const afterDocking = useRef<(() => void) | undefined>();
  const referenceContext = appView === 'thirdParty' ? '生活服务' :
    ({transfer:'转账与收款',insights:'账单洞察',cards:'卡片管理',subscriptions:'订阅管理',wealth:'理财规划'} as Partial<Record<BankingSection,string>>)[bankingSection];
  const [collapseReference, setCollapseReference] = useState<string>();
  const clearModeTransition = useCallback(() => {
    modeTimers.current.forEach(window.clearTimeout);
    modeTimers.current = [];
    modeTarget.current = undefined;
    afterDocking.current = undefined;
  }, []);
  useEffect(() => clearModeTransition, [clearModeTransition]);

  const changeNovaMode = useCallback((expand: boolean, onDocked?: () => void) => {
    if (modeTarget.current === expand) {
      if (!expand && agentExpanded && onDocked) afterDocking.current = onDocked;
      else onDocked?.();
      return;
    }
    const reverseInMotion = modeTarget.current !== undefined && agentExpanded === modeTarget.current;
    clearModeTransition();
    const change = () => {
      setAgentExpanded(expand);
      const completeDocking = afterDocking.current;
      afterDocking.current = undefined;
      completeDocking?.();
    };
    if (agentExpanded === expand || !window.matchMedia('(min-width: 1101px)').matches ||
        window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      setAgentModeDirection(null);
      afterDocking.current = onDocked;
      change();
      return;
    }
    // Fade the titles before switching their layout. All entry points use this sequence.
    modeTarget.current = expand;
    afterDocking.current = onDocked;
    if (!expand) setCollapseReference(referenceContext);
    setAgentModeDirection(expand ? 'expanding' : 'collapsing');
    if (reverseInMotion) {
      // The titles are already hidden. Reverse without covering the visible workbench.
      change();
    }
    modeTimers.current = [window.setTimeout(() => {
      if (!reverseInMotion) flushSync(change);
      modeTimers.current.push(window.setTimeout(() => {
        clearModeTransition();
        setAgentModeDirection(null);
      }, 400)); // 380ms panel motion plus one display frame.
    }, reverseInMotion ? 0 : 110)];
  }, [agentExpanded, clearModeTransition, referenceContext]);
  const showWorkbench = useCallback((onDocked?: () => void) => {
    changeNovaMode(false, onDocked);
    if (!window.matchMedia('(min-width: 1101px)').matches) setAgentOpen(false);
  }, [changeNovaMode]);
  const [desktopLayout,setDesktopLayout]=useState(()=>window.matchMedia('(min-width: 1101px)').matches);
  const [novaControls,setNovaControls]=useState<HTMLDivElement|null>(null);
  useEffect(()=>{const media=window.matchMedia('(min-width: 1101px)'); const update=()=>setDesktopLayout(media.matches); media.addEventListener('change',update); return()=>media.removeEventListener('change',update);},[]);
  const [overviewLoading, setOverviewLoading] = useState(true);
  const [overviewError, setOverviewError] = useState('');
  const [selectedCardId, setSelectedCardId] = useState<string>();
  const [pendingCardOperationId, setPendingCardOperationId] = useState<string>();
  const [subscriptionFocusId, setSubscriptionFocusId] = useState<string>();
  const [selectedSubscriptionId, setSelectedSubscriptionId] = useState<string>();
  useEffect(() => {
    setSelectedSubscriptionId(current => subscriptions.some(item => item.subscription_id === current && item.status === 'ACTIVE') ? current : undefined);
  }, [subscriptions]);
  useEffect(() => { setBillNavigation(undefined); }, [user?.user_id]);
  const [billNavigation,setBillNavigation]=useState<{id:string;target:BillResultTarget;action?:NovaBillAction}>();
  const [billPageContext, setBillPageContext] = useState<NovaPageContext>({ version: 1, page: 'insights' });
  const [thirdPartyPageContext, setThirdPartyPageContext] = useState<NovaPageContext>({ version: 1, page: 'thirdParty' });
  const updateThirdPartyPageContext = useCallback((context: NovaPageContext) => setThirdPartyPageContext(context), []);
  const updateBillPageContext = useCallback((context: NovaPageContext) => setBillPageContext(context), []);
  const [highlightedPaymentRequest, setHighlightedPaymentRequest] = useState('');
  const [handoffPaymentRequests,setHandoffPaymentRequests]=useState<string[]>([]);
  const [workspaceJump, setWorkspaceJump] = useState<string>();
  const navigationVersion = useRef(0);

  // 人工接管：把聊天任务卡已填写的内容填入本页原表单，由本人在原表单继续。
  useEffect(() => {
    const navigate = (event: Event) => {
      const visit = ++navigationVersion.current;
      const { destination, service, prefill } = (event as CustomEvent<{
        destination: BankingSection | 'calendar' | 'thirdParty';
        service?: 'flower' | 'cake';
        prefill?: ManualPrefill;
      }>).detail;
      showWorkbench(() => {
        if (visit !== navigationVersion.current) return;
        setWorkspaceJump(undefined);
        setScheduledFocus(undefined);
        setTransferFocus(undefined);
        setRecipientPanel(null);
        setSubscriptionFocusId(undefined);
        setHandoffPaymentRequests([]);
        setBillNavigation(undefined);
        if (destination === 'calendar' || destination === 'thirdParty') {
          const tab = destination === 'calendar' ? 'calendar' : service;
          setManualService(tab ? { tab } : undefined);
          setAppView('thirdParty');
        } else {
          setAppView('banking');
          setBankingSection(destination);
        }
        setStatus('');
        if (prefill?.key.startsWith('contact:')) setTransferTab('contacts');
        if (prefill) offerManualPrefill(prefill);
      });
    };
    window.addEventListener('nova-manual-navigate', navigate);
    return () => window.removeEventListener('nova-manual-navigate', navigate);
  }, [showWorkbench]);

  useEffect(() => {
    if (agentExpanded || !workspaceJump) return;
    if (workspaceJump === 'top') {
      bankShellRef.current?.scrollTo({top:0, behavior:'instant'});
      window.scrollTo({top:0, behavior:'instant'});
    } else if (!focusWorkspaceTarget(workspaceJump)) return;
    setWorkspaceJump(undefined);
  }, [workspaceJump, agentExpanded, appView, bankingSection]);

  useEffect(() => {
    if (!transferFocus || agentExpanded || appView !== 'banking' || bankingSection !== 'transfer') return;
    const paymentRow = highlightedPaymentRequest
      ? document.getElementById('payment-request-' + highlightedPaymentRequest)
      : null;
    if (transferFocus === 'request' && highlightedPaymentRequest && !paymentRow && overviewLoading) return;
    const target = transferFocus === 'request'
      ? paymentRow ?? document.getElementById('payment-requests')
      : document.getElementById('transfer-focus-' + transferFocus);
    const region = transferFocus === 'form' || transferFocus === 'scheduled'
      ? target?.closest<HTMLElement>('.transfer-compose')
      : transferFocus === 'collection' ? target?.closest<HTMLElement>('.transfer-request-create') : undefined;
    if (focusWorkspaceTarget(target, region)) setTransferFocus(undefined);
  }, [transferFocus, transferTab, agentExpanded, appView, bankingSection, highlightedPaymentRequest, paymentRequests, overviewLoading]);

  useManualPrefill(['transfer','collection','payment_request','subscription'],({key,draft,task,handoff={}})=>{
    const text=(value:unknown)=>typeof value==='string'?value:'';
    const known=(id:unknown)=>typeof id==='string'&&accounts.some(account=>account.account_id===id);
    if(key.startsWith('transfer:')){
      // 银行已生成待确认的转账：在本页“转账任务”中继续确认，不再重填表单，避免同一笔转账提交两次。
      const snapshot=task.task as bank.TaskSnapshot|null|undefined;
      setTransferTab('transfer');
      if (snapshot && snapshot.phase !== 'FINISHED') {
        setPaymentTask(undefined);
        setActiveTask(snapshot);
        if (user) localStorage.removeItem('active-payment-request-' + user.user_id);
        setHandoffTransferId(snapshot.task_id);
        setTransferFocus('task');
        if(user)localStorage.setItem(`active-task-${user.user_id}`,snapshot.task_id);
        return;
      }
      setHandoffTransferId(undefined);
      // 卡片只显示脱敏号码；完整号码与收款账户由服务端在接管时交回。
      const usable=(value:string)=>!!value&&!/[*•]/.test(value);
      const phone=draft.clearPhone?'':usable(text(draft.phone))?text(draft.phone):text(handoff.phone);
      const card=draft.clearCard?'':usable(text(draft.card))?text(draft.card):text(handoff.card);
      // 只有收款人未在卡片上改动时，才沿用服务端核实过的收款账户。
      const original=(task.form as {recipient?:string}|undefined)?.recipient;
      const target=text(draft.recipient)===original?text(handoff.to_account):'';
      setRecipientName(text(draft.recipient));
      setRecipientMode(card&&!phone?'card':'phone');
      setRecipientNumbers({card,phone});
      setRecipientAccountIds({card:card?target:'',phone:phone?target:''});
      setAmount(text(draft.amount));setNote(text(draft.note));
      if(known(draft.payer)&&accounts.some(a=>a.account_id===draft.payer&&canPayTransfer(a.account_type)))setFromAccount(draft.payer as string);
      setTransferMode(draft.executionMode==='scheduled'?'scheduled':'instant');setScheduledAt(text(draft.scheduledAt));
      setTransferError('');
      setTransferFocus('form');
    }else if(key.startsWith('collection:')){
      setTransferTab('collection');
      setTransferFocus('collection');
      const view=(task as Partial<import('./services/nova').NovaCollectionCard>).card;
      const selected=Array.isArray(draft.selected)?draft.selected:view?.options.payers.filter(option=>option.selected).map(option=>option.option_id);
      if(selected)setRequestPayerIds(selected.filter((id):id is string=>typeof id==='string'));
      if(known(draft.account))setRequestAccountId(draft.account as string);
      setRequestAmount(text(draft.amount));setSplitEqually(!!draft.split);setRequestNote(text(draft.note));setRequestError('');
    }else if(key.startsWith('payment_request:')){
      const requests=(task.requests as bank.PaymentRequest[]|undefined)??[];
      const view=(task as Partial<import('./services/nova').NovaPaymentRequestTask>).card;
      const selected=view?.options.requests.filter(request=>request.selected).map(request=>request.option_id)??[];
      const actionable=requests.filter(request=>['PENDING','ACCEPTED'].includes(request.status));
      const target=requests.find(request=>request.payment_request_id===selected[0])??
        (requests.length===1?requests[0]:actionable.length===1?actionable[0]:undefined);
      setHandoffPaymentRequests(selected);
      const payer=view?.fields.payer_account_id;
      if(typeof payer==='string'&&accounts.some(account=>account.account_id===payer&&canPayTransfer(account.account_type)))setFromAccount(payer);
      setTransferTab('requests');
      setHighlightedPaymentRequest(target?.payment_request_id ?? '');
      setTransferFocus('request');
    }else if(key.startsWith('subscription:')){
      const view=(task as Partial<import('./services/nova').NovaChatSubscriptionTask>).card;
      const id=view?.fields.subscription_id??(task.subscription_id as string|null|undefined)??(task.subscription as bank.Subscription|null|undefined)?.subscription_id;
      if (id) {
        const target = subscriptions.find(item => item.subscription_id === id);
        setSelectedSubscriptionId(id);
        setSubscriptionFocusId(id);
        if (!target) setStatus('找不到这项订阅，请刷新后重试。');
      }
    }
  },accounts.length>0);

  useManualPrefill(['bill'], ({task}) => {
    const action=task as unknown as NovaBillAction;
    if (action.action_id) setBillNavigation({id:crypto.randomUUID(),target:action.target??{section:'overview'},action});
  }, appView==='banking'&&bankingSection==='insights');

  const [isAuthenticating, setIsAuthenticating] = useState(false);
  const [isActing, setIsActing] = useState(false);
  const [totpEnabled, setTotpEnabled] = useState(false);
  const [mfaOpen, setMfaOpen] = useState(false);
  const [mfaCode, setMfaCode] = useState('');
  const [mfaError, setMfaError] = useState('');
  const [mfaFactor, setMfaFactor] = useState<bank.SecondFactor | null>(null);
  const [enrollOpen, setEnrollOpen] = useState(false);
  const [enrollData, setEnrollData] = useState<bank.TotpEnroll | null>(null);
  const [enrollCode, setEnrollCode] = useState('');
  const [authenticatorInfoOpen, setAuthenticatorInfoOpen] = useState(false);
  const assetSummary=useAssetSummary(user&&!['U007','U008'].includes(user.user_id)?user.user_id:null,bankRevision,
    appView==='banking'&&['home','wealth'].includes(bankingSection)?bankingSection:null);
  const bankShellRef = useRef<HTMLDivElement>(null);

  const message = (error: unknown) => {
    const detail = (error as { response?: { data?: { detail?: string | { message?: string; capability?: string } } } })?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (detail?.message) return detail.message;
    if (detail?.capability) return `${detail.capability} 暂未实现`;
    return error instanceof Error ? error.message : '请求失败，请稍后重试';
  };

  const load = async () => {
    if (!user || activeBankUser.current !== user.user_id) return;
    const token = localStorage.getItem('token');
    if (!token) {
      logout();
      setStatus(authenticationExpiredMessage);
      return;
    }
    const read = ++bankReadSequence.current;
    const isCurrent = () => read === bankReadSequence.current && activeBankUser.current === user.user_id
      && localStorage.getItem('token') === token;

    setOverviewLoading(true); setOverviewError('');
    try {
      if (['U007', 'U008'].includes(user.user_id)) {
        const [merchantAccounts, merchantTransactions] = await Promise.all([
          bank.accounts(user.user_id),
          bank.history(),
        ]);
        if (!isCurrent()) return;
        setAccounts(merchantAccounts);
        setTransactions(merchantTransactions);
        setBankRevision(value => value + 1);
        return;
      }
      const [a, r, h, requests, subscriptionItems] = await Promise.all([bank.accounts(user.user_id), bank.recipients(), bank.history(), bank.paymentRequests(), bank.listSubscriptions()]);
      if (!isCurrent()) return;
      setAccounts(a); setRecipients(r); setTransactions(h); setPaymentRequests(requests); setSubscriptions(subscriptionItems);
      setBankRevision(value => value + 1);
      const defaultFrom = a.find(acc => acc.account_type === 'savings')?.account_id || a[0]?.account_id || '';
      const defaultPayer = a.find(acc => canPayTransfer(acc.account_type))?.account_id || '';
      setFromAccount(current => current && a.some(acc => acc.account_id === current && canPayTransfer(acc.account_type)) ? current : defaultPayer);
      setRequestPayerIds(current => current.filter(id => r.some(rec => rec.user_id === id)));
      setRequestAccountId(current => current && a.some(acc => acc.account_id === current) ? current : defaultFrom);
      bank.totpStatus().then(s => { if (isCurrent()) setTotpEnabled(s.enabled); }).catch(() => {});
    } catch (error) {
      if (isCurrent()) {
        setStatus(message(error));
        setOverviewError('账户与订阅读取失败，请重试。');
      }
    } finally {
      if (isCurrent()) setOverviewLoading(false);
    }
  };

  useEffect(() => { load(); }, [user?.user_id]); // eslint-disable-line react-hooks/exhaustive-deps
  // NOVA 聊天中的联系人卡保存或删除后，刷新页面上的联系人与收款对象。
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const refresh = () => { void loadRef.current(); };
    window.addEventListener(CONTACTS_CHANGED_EVENT, refresh);
    return () => window.removeEventListener(CONTACTS_CHANGED_EVENT, refresh);
  }, []);
  useEffect(() => {
    if (appView !== 'banking' || bankingSection !== 'transfer' || transferTab !== 'transfer') {
      setRecipientPanel(null);
    }
  }, [appView, bankingSection, transferTab]);
  useEffect(() => {
    if (!user || !activeTask || !['WAITING_EXECUTION', 'EXECUTING', 'RECONCILING'].includes(activeTask.phase)) return;
    const token = localStorage.getItem('token');
    let live = true;
    let polling = false;
    let lastPolledMessage: string | undefined;
    const showPolledStatus = (text: string) => {
      if (text === lastPolledMessage) return;
      lastPolledMessage = text;
      setNotice(current => current.message === text ? current : { message: text, dismissed: false });
    };
    const isCurrent = () => live && activeBankUser.current === user.user_id && localStorage.getItem('token') === token;
    const timer = window.setInterval(async () => {
      if (polling || !isCurrent()) return;
      polling = true;
      try {
        const task = await bank.getTask(activeTask.task_id);
        if (!isCurrent()) return;
        setActiveTask(task); showPolledStatus(task.message);
        if (task.phase === 'FINISHED') {
          localStorage.removeItem('scheduled-task-' + user.user_id);
          await load();
        }
      } catch (error) {
        if (isCurrent()) showPolledStatus(message(error));
      } finally {
        polling = false;
      }
    }, 1500);
    return () => { live = false; window.clearInterval(timer); };
  }, [user?.user_id, activeTask?.task_id, activeTask?.phase]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    setActiveTask(null);
    if (!user) return;
    const userId = user.user_id;
    const token = localStorage.getItem('token');
    let cancelled = false;
    const isCurrent = () => !cancelled && activeBankUser.current === userId && localStorage.getItem('token') === token;
    const scheduledKey = `scheduled-task-${userId}`;
    const activeKey = `active-task-${userId}`;
    const scheduledTaskId = localStorage.getItem(scheduledKey);
    const activeTaskId = localStorage.getItem(activeKey);
    const legacySession = localStorage.getItem(`transfer-session-${userId}`);
    const restoredPayment = paymentTask?.taskId === activeTaskId;
    async function restoreTransfer() {
      const ids = restoredPayment ? [activeTaskId] : [...new Set([scheduledTaskId, activeTaskId])];
      for (const taskId of ids) {
        if (!taskId) continue;
        try {
          const task = await bank.getTask(taskId);
          if (!isCurrent()) return;
          if (task.phase === 'FINISHED' && taskId === scheduledTaskId && !restoredPayment) {
            localStorage.removeItem(scheduledKey);
            if (taskId === activeTaskId) localStorage.removeItem(activeKey);
          } else {
            setActiveTask(current => current ?? task);
            return;
          }
        } catch (error) {
          if (!isCurrent()) return;
          const code = (error as { response?: { status?: number } }).response?.status;
          if (code !== 404) { setStatus(message(error)); return; }
          if (taskId === activeTaskId) localStorage.removeItem(activeKey);
          if (taskId === scheduledTaskId) localStorage.removeItem(scheduledKey);
        }
      }
      // Only recover an existing task from the retired transfer conversation.
      if (!legacySession || restoredPayment) return;
      const { task } = await bank.getConversation(legacySession);
      if (!isCurrent() || !task || !task.allowed_actions.length) return;
      setHandoffTransferId(task.task_id);
      setActiveTask(current => current ?? task);
    }
    void restoreTransfer().catch(error => { if (isCurrent()) setStatus(message(error)); });
    return () => { cancelled = true; };
  }, [user?.user_id]);

  const authenticationPending = useRef(false);
  const authenticate = async (event: FormEvent) => {
    event.preventDefault();
    if (authenticationPending.current) return;
    authenticationPending.current = true; setStatus(''); setIsAuthenticating(true);
    try {
      const result = loginMode === 'login' ? await bank.login(phone, password) : await bank.register(name, phone, password);
      localStorage.setItem('token', result.access_token);
      localStorage.setItem('bank-user', JSON.stringify(result.user));
      const showWorkspace = () => flushSync(() => { setAgentOpen(true); setAgentExpanded(true); setUser(result.user); });
      if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) { showWorkspace(); return; }

      const root = document.documentElement;
      const app = document.getElementById('root')!;
      const controls = new AbortController();
      const blockInput = (event: Event) => event.preventDefault();
      const capture = { capture: true, passive: false, signal: controls.signal };
      window.addEventListener('wheel', blockInput, capture);
      window.addEventListener('touchmove', blockInput, capture);
      window.addEventListener('keydown', blockInput, capture);
      app.inert = true;
      const phase = (value: 'leaving' | 'revealing') => {
        positionAuthMask(app);
        root.dataset.novaAuth = value;
        return waitForAuthMask(app);
      };
      try {
        await phase('leaving');
        // The same orb travels for 500 ms between the login and NOVA anchors.
        await new Promise<void>(resolve => {
          const finish = () => {
            window.removeEventListener('nova-auth-arrived', finish);
            window.clearTimeout(fallback);
            resolve(phase('revealing'));
          };
          const fallback = window.setTimeout(finish, 1800); // Bound the wait if chat hydration stalls.
          window.addEventListener('nova-auth-arrived', finish);
          root.dataset.novaAuth = 'moving';
          showWorkspace();
        });
      } finally {
        delete root.dataset.novaAuth;
        controls.abort();
        app.inert = false;
      }
    } catch (error) { setStatus(`${loginMode === 'login' ? '登录' : '注册'}失败：${message(error)}`); }
    finally { authenticationPending.current = false; setIsAuthenticating(false); }
  };

  const captureOperationSession = () => {
    const owner = user?.user_id;
    const isActive = captureActiveSession();
    return () => !!owner && activeBankUser.current === owner && isActive();
  };

  const preparingTransfer = useRef<symbol | null>(null);
  const transferDraftRequest = useRef<{ key: string; request_id: string; operation_id: string } | null>(null);
  const submitTransfer = async (event: FormEvent) => {
    event.preventDefault();
    if (preparingTransfer.current || isActing || !user) return;
    setStatus(''); setTransferError('');
    if (!fromAccount) return setTransferError('请选择付款账户');
    if (!recipientName.trim()) return setTransferError('请填写收款人户名或备注名');
    if (!/^\d+(\.\d{1,2})?$/.test(amount.trim()) || Number(amount) <= 0) return setTransferError('请输入大于 0 的金额，最多两位小数');
    if (transferMode === 'scheduled') {
      if (!scheduledAt) return setTransferError('请选择定时执行时间');
      if (new Date(fromBeijingInput(scheduledAt)).getTime() <= Date.now()) return setTransferError('定时执行时间必须晚于当前时间');
    }
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    const preparation = Symbol();
    preparingTransfer.current = preparation; setIsActing(true);
    let sent = false;
    try {
      const choice = await bank.resolveTransferRecipient(recipientName.trim(), recipientMode,
        recipientNumbers[recipientMode].trim(), recipientAccountIds[recipientMode]);
      if (!isCurrent()) return;
      const draft = {
        from_account: fromAccount,
        to_account: choice.account_id,
        recipient_phone: recipientMode === 'phone' && recipientNumbers.phone.trim()
          ? recipientNumbers.phone.trim() : undefined,
        recipient_card_number: recipientMode === 'card' && recipientNumbers.card.trim()
          ? recipientNumbers.card.trim() : undefined,
        amount: Number(amount), note: note.trim() ? note : null,
        note_source: note.trim() ? 'manual' as const : 'cleared' as const,
        scheduled_at: transferMode === 'scheduled' ? fromBeijingInput(scheduledAt) : undefined,
      };
      const key = JSON.stringify([user.user_id, draft]);
      if (transferDraftRequest.current?.key !== key) {
        transferDraftRequest.current = { key, request_id: newId(), operation_id: newId() };
      }
      const { request_id, operation_id } = transferDraftRequest.current;
      sent = true;
      const task = await bank.createTransferTask({ ...draft, request_id, operation_id });
      if (!isCurrent()) return;
      transferDraftRequest.current = null;
      if (user && transferMode === 'scheduled') {
        localStorage.setItem(`scheduled-task-${user.user_id}`, task.task_id);
      }
      setActiveTask(task); setTransferFocus('task'); setStatus(task.message);
      if (user) localStorage.setItem(`active-task-${user.user_id}`, task.task_id);
    } catch (error) {
      if (!isCurrent()) return;
      const statusCode = (error as { response?: { status: number } })?.response?.status;
      setTransferError(sent && (!statusCode || statusCode >= 500)
        ? '暂时无法核对草稿。保留当前输入，再点“核对转账”可接回这笔。'
        : message(error));
    } finally {
      if (preparingTransfer.current === preparation) preparingTransfer.current = null;
      if (isCurrent()) setIsActing(false);
    }
  };

  const chooseTransferRecipient = (choice: TransferChoice) => {
    setRecipientName(choice.name);
    setRecipientMode(choice.cardNumber ? 'card' : 'phone');
    setRecipientNumbers({ card: choice.cardNumber || '', phone: choice.phoneNumber || '' });
    setRecipientAccountIds({ card: choice.cardAccountId || choice.accountId,
      phone: choice.phoneAccountId || choice.accountId });
    setRecipientPanel(null); setStatus('');
  };

  const saveEditedNote = async () => {
    if (!activeTask || editingNote === null) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true);
    try {
      const updated = await bank.modifyTask(activeTask, {
        operation_id: newId(), from_account: activeTask.operation.from_account,
        to_account: activeTask.operation.to_account, amount: activeTask.operation.amount,
        note: editNoteCleared ? null : editingNote,
        note_source: editNoteCleared ? 'cleared' : 'manual',
      });
      if (!isCurrent()) return;
      setActiveTask(updated); setEditingNote(null); setStatus('备注已更新，请重新确认新计划');
    } catch (error) { if (isCurrent()) setStatus(message(error)); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const sendingPaymentRequest = useRef<symbol | null>(null);
  const paymentRequestDraft = useRef<{ payloadKey: string; idempotencyKey: string } | null>(null);
  const submitPaymentRequest = async (event: FormEvent) => {
    event.preventDefault();
    if (sendingPaymentRequest.current || isActing || !user) return;
    setStatus(''); setRequestError('');
    if (requestPayerIds.length === 0 || !requestAccountId) return setRequestError('请至少选择一位付款人和收款账户');
    if (!/^\d+(\.\d{1,2})?$/.test(requestAmount.trim()) || Number(requestAmount) <= 0) return setRequestError('请输入大于 0 的金额，最多两位小数');
    const amountFen = Math.round(Number(requestAmount) * 100);
    if (splitEqually && amountFen % requestPayerIds.length !== 0) {
      return setRequestError('总金额无法精确均分到分，请调整金额');
    }

    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    const payload = {
      payer_user_ids: [...requestPayerIds].sort(),
      receive_account_id: requestAccountId,
      amount: Number(requestAmount),
      split_equally: splitEqually,
      note: requestNote || undefined,
    };
    const payloadKey = JSON.stringify([user.user_id, payload]);
    if (paymentRequestDraft.current?.payloadKey !== payloadKey) {
      paymentRequestDraft.current = { payloadKey, idempotencyKey: newId() };
    }
    const submission = paymentRequestDraft.current;
    const sending = Symbol();
    sendingPaymentRequest.current = sending;
    setIsActing(true);
    try {
      const requests = await bank.createPaymentRequestBatch({ ...payload, idempotency_key: submission.idempotencyKey });
      if (!isCurrent() || paymentRequestDraft.current !== submission) return;
      paymentRequestDraft.current = null;
      setRequestAmount(current => current === requestAmount ? '' : current);
      setRequestNote(current => current === requestNote ? '' : current);
      setStatus('已向 ' + requests.length + ' 人发出收款申请');
      await load();
    } catch (error) {
      if (!isCurrent() || paymentRequestDraft.current !== submission) return;
      const statusCode = (error as { response?: { status: number } })?.response?.status;
      setRequestError(!statusCode || statusCode === 408 || statusCode >= 500
        ? '暂时无法核对发送结果。保留当前输入，再点“发出收款申请”可核对原批次。'
        : message(error));
    } finally {
      if (sendingPaymentRequest.current === sending) sendingPaymentRequest.current = null;
      if (isCurrent()) setIsActing(false);
    }
  };

  const actOnPaymentRequest = async (request: bank.PaymentRequest, action: 'accept' | 'reject' | 'cancel') => {
    if (isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus('');
    try {
      if (action === 'accept') {
        if (!fromAccount) throw new Error('请选择付款账户');
        const task = await bank.acceptPaymentRequest(request, fromAccount);
        if (!isCurrent()) return;
        const payment = { taskId: task.task_id, requestId: request.payment_request_id };
        setPaymentTask(payment);
        setActiveTask(task);
        if (user && task.phase !== 'FINISHED') {
          localStorage.setItem('active-task-' + user.user_id, task.task_id);
          localStorage.setItem('active-payment-request-' + user.user_id, JSON.stringify(payment));
        }
        setHighlightedPaymentRequest(request.payment_request_id);
        setTransferFocus('task');
        setStatus(task.message);
        await load();
        return;
      }
      else if (action === 'reject') await bank.rejectPaymentRequest(request);
      else await bank.cancelPaymentRequest(request);
      if (!isCurrent()) return;
      setStatus(action === 'reject' ? '已拒绝收款申请' : '已取消收款申请');
      await load();
    } catch (error) { if (isCurrent()) setStatus(message(error)); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const reviewBillSubscription = async (id: string) => {
    if (isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    const visit=navigationVersion.current;
    setIsActing(true); setStatus('');
    try {
      const subscription = subscriptions.find(item => item.subscription_id === id) || (await bank.listSubscriptions()).find(item => item.subscription_id === id);
      if (!isCurrent() || visit !== navigationVersion.current) return;
      if (!subscription) throw new Error('订阅已变化，请刷新后重试');
      const preview = await bank.previewSubscriptionCancellation(subscription);
      if (!isCurrent() || visit !== navigationVersion.current) return;
      openSection('subscriptions', false);
      setSelectedSubscriptionId(id);
      setSubscriptionFocusId(id);
      setPendingChargeSubscription(null); setPendingSubscription(preview.subscription);
      setSubscriptionCancellationToken(preview.confirmation_token);
    } catch (error) { if (isCurrent() && visit === navigationVersion.current) setStatus(message(error)); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const beginSubscriptionCancellation = async (subscription: bank.Subscription) => {
    if (isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setSubscriptionError(null); setPendingSubscription(subscription); setSubscriptionCancellationToken('');
    setPendingChargeSubscription(null); setSubscriptionChargeId('');
    try {
      const preview = await bank.previewSubscriptionCancellation(subscription);
      if (!isCurrent()) return;
      setPendingSubscription(preview.subscription);
      setSubscriptionCancellationToken(preview.confirmation_token);
    } catch (error) {
      if (isCurrent()) setSubscriptionError({ id: subscription.subscription_id, message: message(error) });
    } finally {
      if (isCurrent()) setIsActing(false);
    }
  };

  const confirmSubscriptionCancellation = async () => {
    if (!pendingSubscription || !subscriptionCancellationToken || isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus(''); setSubscriptionError(null);
    try {
      const updated = await bank.cancelSubscription(pendingSubscription, subscriptionCancellationToken);
      if (!isCurrent()) return;
      setSubscriptions(items => items.map(item => item.subscription_id === updated.subscription_id ? updated : item));
      setPendingSubscription(null); setSubscriptionCancellationToken('');
      await load();
    } catch (error) { if (isCurrent()) setSubscriptionError({ id: pendingSubscription.subscription_id, message: message(error) }); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const restoreSubscriptionForTesting = async (subscription: bank.Subscription) => {
    if (isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus(''); setSubscriptionError(null);
    try {
      const updated = await bank.restoreSubscriptionForTesting(subscription);
      if (!isCurrent()) return;
      setSubscriptions(items => items.map(item => item.subscription_id === updated.subscription_id ? updated : item));
      await load();
    } catch (error) { if (isCurrent()) setSubscriptionError({ id: subscription.subscription_id, message: message(error) }); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const confirmSubscriptionCharge = async () => {
    if (!pendingChargeSubscription || !subscriptionChargeId || isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus(''); setSubscriptionError(null);
    try {
      const result = await bank.simulateSubscriptionCharge(pendingChargeSubscription, subscriptionChargeId);
      if (!isCurrent()) return;
      setSubscriptions(items => items.map(item => item.subscription_id === result.subscription.subscription_id ? result.subscription : item));
      setPendingChargeSubscription(null); setSubscriptionChargeId('');
      await load();
    } catch (error) { if (isCurrent()) setSubscriptionError({ id: pendingChargeSubscription.subscription_id, message: message(error) }); }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const showTransferResult = async (task: bank.TaskSnapshot) => {
    setActiveTask(task); setStatus(task.message);
    if (task.phase !== 'FINISHED') return;
    if (user) {
      localStorage.removeItem(`scheduled-task-${user.user_id}`);
      localStorage.removeItem(`active-task-${user.user_id}`);
      if (paymentTask?.taskId === task.task_id) localStorage.removeItem(`active-payment-request-${user.user_id}`);
    }
    setAmount(''); setNote(''); setScheduledAt(''); await load();
  };

  const actOnTask = async (action: 'confirm' | 'accept' | 'cancel' | 'reconcile') => {
    if (!activeTask?.allowed_actions.includes(action) || isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true);
    try {
      const transition = { confirm: bank.confirmTask, accept: bank.acceptTask, cancel: bank.cancelTask, reconcile: bank.reconcileTask };
      let task = await transition[action](activeTask, newId());
      if (!isCurrent()) return;
      if (action === 'confirm' && task.allowed_actions.includes('accept')) {
        setActiveTask(task); setStatus(task.message);
        task = await bank.acceptTask(task, newId());
      }
      if (!isCurrent()) return;
      await showTransferResult(task);
      if (isCurrent() && action === 'confirm' && task.allowed_actions.includes('verify')) openTransferVerification();
    } catch (error) {
      if (!isCurrent()) return;
      const latest = await bank.getTask(activeTask.task_id).catch(() => null);
      if (!isCurrent()) return;
      if (latest && latest.state_version !== activeTask.state_version) await showTransferResult(latest);
      else setStatus(message(error));
    }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const errorCode = (error: unknown) =>
    (error as { response?: { data?: { detail?: { code?: string } } } })?.response?.data?.detail?.code;

  const openTransferVerification = () => {
    setMfaCode(''); setMfaError(''); setMfaFactor(null); setMfaOpen(true);
  };

  // 提交 TOTP 验证码完成红色路径强验证。
  const submitMfa = async () => {
    if (!activeTask || !mfaFactor || mfaCode.length !== 6 || isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus(''); setMfaError('');
    try {
      let task = await bank.verifyTask(activeTask, newId(), mfaCode, mfaFactor);
      if (!isCurrent()) return;
      setActiveTask(task); setStatus(task.message); setMfaOpen(false); setMfaCode('');
      if (task.allowed_actions.includes('accept')) {
        task = await bank.acceptTask(task, newId());
      }
      if (isCurrent()) await showTransferResult(task);
    } catch (error) {
      if (!isCurrent()) return;
      const latest = await bank.getTask(activeTask.task_id).catch(() => null);
      if (!isCurrent()) return;
      if (latest && !latest.allowed_actions.includes('verify')) {
        setMfaOpen(false); setMfaCode(''); await showTransferResult(latest);
      } else {
        if (latest) setActiveTask(latest);
        setMfaError(message(error));
      }
      // 尚未绑定验证器时，直接引导去绑定。
      if (isCurrent() && errorCode(error) === 'TOTP_NOT_ENROLLED') { setMfaOpen(false); setMfaCode(''); void startEnroll(); }
    } finally { if (isCurrent()) setIsActing(false); }
  };

  // 打开绑定弹窗：向后端申请新密钥与二维码。
  const openEnroll = () => {
    if (isActing) return;
    setStatus('');
    if (totpEnabled) { setAuthenticatorInfoOpen(true); return; }
    void startEnroll();
  };
  const startEnroll = async () => {
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    try {
      const data = await bank.totpEnroll();
      if (!isCurrent()) return;
      setEnrollData(data); setEnrollCode(''); setEnrollOpen(true);
    } catch (error) {
      if (!isCurrent()) return;
      if (errorCode(error) === 'TOTP_ALREADY_ENROLLED') setTotpEnabled(true);
      setStatus(message(error));
    }
  };

  // 确认绑定：校验一次验证码后正式启用。
  const submitEnroll = async () => {
    if (enrollCode.length !== 6 || isActing) return;
    const isCurrent = captureOperationSession();
    if (!isCurrent()) return;
    setIsActing(true); setStatus('');
    try {
      await bank.totpConfirm(enrollCode);
      if (!isCurrent()) return;
      setTotpEnabled(true); setEnrollOpen(false); setEnrollData(null); setEnrollCode('');
      setStatus('验证器绑定成功，后续大额转账可用它完成身份验证');
    } catch (error) {
      if (!isCurrent()) return;
      if (errorCode(error) === 'TOTP_ALREADY_ENROLLED') {
        setTotpEnabled(true); setEnrollOpen(false); setEnrollData(null); setEnrollCode('');
      }
      setStatus(message(error));
    }
    finally { if (isCurrent()) setIsActing(false); }
  };

  const logout = () => {
    activeBankUser.current = undefined;
    bankReadSequence.current++;
    setOverviewLoading(false); setOverviewError('');
    setTransferError(''); setRequestError(''); setSubscriptionError(null);
    clearModeTransition();
    setAgentModeDirection(null);
    manualDrafts.clear();
    transferDraftRequest.current = null;
    paymentRequestDraft.current = null;
    preparingTransfer.current = null;
    sendingPaymentRequest.current = null;
    setIsActing(false);
    localStorage.removeItem('token'); localStorage.removeItem('bank-user');
    setUser(null); setAccounts([]); setRecipients([]); setTransactions([]); setPaymentRequests([]); setSubscriptions([]); setPendingSubscription(null); setSubscriptionCancellationToken(''); setPendingChargeSubscription(null); setSubscriptionChargeId('');
    setActiveTask(null); setStatus('');
    setFromAccount(''); setRecipientName(''); setRequestPayerIds([]); setRequestAccountId(''); setScheduledAt('');
    setRecipientMode('phone'); setRecipientNumbers({ card: '', phone: '' }); setRecipientAccountIds({ card: '', phone: '' }); setRecipientPanel(null);
    setAmount(''); setNote(''); setEditingNote(null); setEditNoteCleared(false); setTransferMode('instant');
    setRequestAmount(''); setRequestNote(''); setSplitEqually(false);
    setHandoffTransferId(undefined); setTransferTab('transfer'); setPaymentTask(undefined); setTransferFocus(undefined);
    setTotpEnabled(false); setMfaOpen(false); setMfaCode(''); setEnrollOpen(false); setEnrollData(null); setEnrollCode(''); setAuthenticatorInfoOpen(false);
    setSelectedCardId(undefined); setSelectedSubscriptionId(undefined);
    setBillPageContext({ version: 1, page: 'insights' });
    setThirdPartyPageContext({ version: 1, page: 'thirdParty' });
    setScheduledFocus(undefined);
    setAppView('banking'); setBankingSection('home'); setAgentOpen(window.matchMedia('(min-width: 1101px)').matches); setAgentExpanded(true); setHighlightedPaymentRequest('');
  };

  const signOut = async () => {
    // Stop new operation steps immediately while NOVA prepares a blank conversation.
    const token = beginSignOut();
    if (!token) return;
    try {
      await prepareNovaLogout.current?.();
    } finally {
      if (localStorage.getItem('token') === token) logout();
      finishSignOut(token);
    }
  };

  useEffect(()=>{
    const expired=()=>{logout();setStatus(authenticationExpiredMessage);};
    window.addEventListener(AUTHENTICATION_EXPIRED_EVENT,expired);
    return()=>window.removeEventListener(AUTHENTICATION_EXPIRED_EVENT,expired);
  },[]);

  const goToBankPayment = async (paymentRequestId?: string, accountId?:string) => {
    const visit=openSection('transfer', false);
    setHighlightedPaymentRequest(paymentRequestId || '');
    setHandoffPaymentRequests([]);
    if(accountId&&accounts.some(account=>account.account_id===accountId))setFromAccount(accountId);
    setTransferTab('requests');
    await load();
    if (visit===navigationVersion.current) setTransferFocus('request');
  };

  const requestFen = Math.round((Number(requestAmount) || 0) * 100);
  const requestRecipients = [
    ...recipients.map(item => ({ user_id: item.user_id, name: item.name, label: item.nickname || item.name, number: item.phone ? `手机号 ${item.phone}` : item.card_masked ? `银行卡尾号 ${item.card_masked.slice(-4)}` : '', saved: true })),
  ];
  const splitIsExact = requestPayerIds.length > 0 && requestFen % requestPayerIds.length === 0;
  const perPersonFen = splitEqually && requestPayerIds.length > 0 ? requestFen / requestPayerIds.length : requestFen;
  const requestTotalFen = splitEqually ? requestFen : requestFen * requestPayerIds.length;
  // 最近流水每页 5 笔；流水变少时页码自动回到有效范围
  const LEDGER_PAGE_SIZE = 5;
  const ledgerPages = Math.max(1, Math.ceil(transactions.length / LEDGER_PAGE_SIZE));
  const ledgerPageIndex = Math.min(ledgerPage, ledgerPages - 1);
  const ledgerRows = transactions.slice(ledgerPageIndex * LEDGER_PAGE_SIZE, (ledgerPageIndex + 1) * LEDGER_PAGE_SIZE);
  const accountName = (type: string) => type === 'savings' ? '活期账户' : type === 'credit' ? '信用账户' : '银行账户';
  const transferPayers = accounts.filter(a => canPayTransfer(a.account_type));
  const payerOption = (a: bank.Account) => `${accountName(a.account_type)} ${maskCard(a.card_number)} · 可用 ${formatFen(a.available_fen ?? Math.round(a.balance * 100))}`;

  const openSection = (section: BankingSection, target: string | false = 'top', onDocked?: () => void) => {
    const visit=++navigationVersion.current;
    setWorkspaceJump(target||undefined);
    setScheduledFocus(undefined);
    setTransferFocus(undefined);
    setSubscriptionFocusId(undefined);
    if (section==='insights') setBillNavigation(undefined);
    if (bankingSection !== section || appView !== 'banking') {
      setStatus('');
      setSelectedCardId(undefined); setSelectedSubscriptionId(undefined);
      if (section === 'insights') setBillPageContext({ version: 1, page: 'insights' });
    }
    setAppView('banking'); setBankingSection(section);
    showWorkbench(onDocked && (() => { if (visit === navigationVersion.current) onDocked(); }));
    return visit;
  };
  const switchAgentMode = () => {
    if (!window.matchMedia('(min-width: 1101px)').matches) { setAgentOpen(value => !value); return; }
    if (afterDocking.current) return;
    setAgentOpen(true);
    changeNovaMode(!(modeTarget.current ?? novaExpanded));
  };
  const openServices = (taskId?: string) => {
    const visit = ++navigationVersion.current;
    setWorkspaceJump(taskId ? undefined : 'top');
    setScheduledFocus(undefined);
    setTransferFocus(undefined);
    setSubscriptionFocusId(undefined);
    if (appView !== 'thirdParty') {
      setStatus('');
      setManualService(undefined);
      setThirdPartyPageContext({ version: 1, page: 'thirdParty' });
    }
    if (taskId) {
      showWorkbench(() => {
        if (visit !== navigationVersion.current) return;
        setAppView('thirdParty');
        setManualService({ tab: 'calendar' });
        setScheduledFocus({ taskId });
      });
    } else {
      setAppView('thirdParty');
      showWorkbench();
    }
  };
  const openTransfer = (tab: TransferTab, scheduled = false) => {
    openSection('transfer', false);
    setTransferTab(tab);
    setTransferFocus(scheduled?'scheduled':tab==='collection'?'collection':tab==='requests'?'request':'form');
    if (tab === 'transfer') setHandoffTransferId(undefined);
    if (scheduled) setTransferMode('scheduled');
  };
  const reviewCardOperation = (operationId: string) => openSection('cards', false, () => setPendingCardOperationId(operationId));
  const clearScheduledFocus = useCallback(() => setScheduledFocus(undefined), []);
  const dispatchScheduledTask = (task: bank.ScheduledTask) => {
    const id = task.dispatch_request_id;
    if (!id || !user) return;
    const openOnly = task.dispatch_pending === false && !!task.dispatch_session_id;
    setNovaPrompts(items => [...items, { id: openOnly ? newId() : id, text: task.description,
      context: { version: 1, page: 'home' }, userId: user.user_id,
      sessionId: task.dispatch_session_id, openOnly }]);
    showWorkbench();
    setAgentOpen(true);
  };

  if (!user) return <LoginPage mode={loginMode} phone={phone} password={password} name={name}
    busy={isAuthenticating} status={status} onPhone={setPhone} onPassword={setPassword} onName={setName}
    onSubmit={authenticate} onMode={() => { setLoginMode(loginMode === 'login' ? 'register' : 'login'); setStatus(''); }} />;

  if (['U007', 'U008'].includes(user.user_id)) return <><BeijingClock /><button className="secondary" onClick={() => setBankingSection(section => section === 'audit' ? 'home' : 'audit')}>{bankingSection === 'audit' ? '返回商户工作台' : '操作记录'}</button><ContentBoundary key={bankingSection} fallback={<WorkspaceUnavailable />}><Suspense fallback={<main className="auth"><section className="card"><p>正在加载商户工作台…</p></section></main>}>
    {bankingSection === 'audit' ? <Audit key={user.user_id} /> : <MerchantDashboard user={user} accounts={accounts} transactions={transactions} revision={bankRevision} accountsLoading={overviewLoading} accountError={overviewError} onRefresh={load} onLogout={logout} />}
  </Suspense></ContentBoundary></>;

  const confirmationCard = activeTask?.confirmation_card;
  const payerCardTail = confirmationCard?.payer_card_masked?.slice(-4)
    || accounts.find(account => account.account_id === confirmationCard?.from_account)?.transfer_card_number?.slice(-4);

  const linkedPaymentTask = activeTask?.task_id === paymentTask?.taskId && paymentRequests.some(
    request => request.payment_request_id === paymentTask?.requestId
  ) ? paymentTask : undefined;
  const reviewHandoff = !!activeTask && activeTask.task_id === handoffTransferId;
  const transferStatus = transferReviewStatus(activeTask);
  const transferTask = activeTask && (
    <div id="transfer-focus-task" tabIndex={-1} className="transfer-task workbench-confirmation">
      <h2>{linkedPaymentTask ? '付款任务' : '转账任务'}</h2>
      {transferStatus && <p>{transferStatus}</p>}
      <TransferConfirmation task={activeTask} payerTail={payerCardTail} payment={Boolean(linkedPaymentTask)} />
      {activeTask.confirmation_card && activeTask.allowed_actions.includes('modify') && <>
        {editingNote === null
          ? <button className="secondary" onClick={() => { setEditingNote(activeTask.confirmation_card?.note || ''); setEditNoteCleared(activeTask.confirmation_card?.note_source === 'cleared'); }}>修改或清空备注</button>
          : <div className="row"><input aria-label="转账备注" maxLength={256} disabled={editNoteCleared} value={editingNote} onChange={e => setEditingNote(e.target.value)} /><label><input type="checkbox" checked={editNoteCleared} onChange={e => setEditNoteCleared(e.target.checked)} />清空</label><button disabled={isActing || (!editNoteCleared && !editingNote.trim())} onClick={saveEditedNote}>保存并重新确认</button><button className="secondary" onClick={() => setEditingNote(null)}>返回</button></div>}
      </>}
      {!confirmationCard && activeTask.scheduled_at && <p className="notice">计划执行时间：{beijingTime(activeTask.scheduled_at)}</p>}
      {!confirmationCard && activeTask.operation.note && <p>备注 {activeTask.operation.note}</p>}
      <div className="confirm">
        {activeTask.allowed_actions.includes('cancel') && <button className="secondary" disabled={isActing} onClick={() => actOnTask('cancel')}>取消任务</button>}
        {activeTask.allowed_actions.includes('confirm') && <button disabled={isActing} onClick={() => actOnTask('confirm')}>{activeTask.scheduled_at ? '确认定时转账' : linkedPaymentTask ? '确认付款' : '确认转账'}</button>}
        {activeTask.allowed_actions.includes('accept') && <button disabled={isActing} onClick={() => actOnTask('accept')}>{linkedPaymentTask ? '继续提交付款' : '继续提交转账'}</button>}
        {activeTask.allowed_actions.includes('verify') && <button disabled={isActing} onClick={openTransferVerification}>身份验证</button>}
        {activeTask.allowed_actions.includes('reconcile') && <button disabled={isActing} onClick={() => actOnTask('reconcile')}>核对银行结果</button>}
      </div>
    </div>
  );

  const novaIsOpen = desktopLayout ? novaExpanded : agentOpen;
  const novaToggleLabel = novaIsOpen ? '收起NOVA' : '展开NOVA';
  const visibleReference = agentModeDirection === 'collapsing' ? collapseReference : referenceContext;
  return <main className={`app prototype-app home-workspace${agentOpen ? ' nova-open' : ''}${novaExpanded ? ' nova-expanded' : ' nova-docked'}${agentModeDirection ? ' nova-mode-changing' : ''}${workbenchCovered ? ' nova-workbench-covered' : ''}`}>
    {!workbenchCovered&&<WorkspaceScrollbar/>}
    <div className="bank-shell" ref={bankShellRef}>
      <aside className="bank-sidebar">
        <button className="brand" onClick={() => openSection('home')} aria-label="返回首页"><span className="brand-mark">N</span><span>NOVA<small>AI BANKING</small></span></button>
        <nav aria-label="主要功能">
          {([['home','概览'],['transfer','转账与收款'],['insights','账单洞察'],['cards','卡片'],['subscriptions','订阅'],['wealth','理财']] as [BankingSection,string][]).map(([key,label]) =>
            <button key={key} data-destination={key} aria-label={label} aria-current={appView === 'banking' && bankingSection === key ? 'page' : undefined} className={appView === 'banking' && bankingSection === key ? 'active' : ''} onClick={() => openSection(key)}><span><NavIcon d={NAV_ICONS[key]} /></span>{label}</button>)}
          <button data-destination="services" aria-label="生活服务" aria-current={appView === 'thirdParty' ? 'page' : undefined} className={appView === 'thirdParty' ? 'active' : ''} onClick={() => openServices()}><span><NavIcon d={NAV_ICONS.services} /></span>生活服务</button>
        </nav>
        <div className="sidebar-bottom">
          <button className={`sidebar-audit-button ${appView === 'banking' && bankingSection === 'audit' ? 'active' : ''}`} data-destination="audit" onClick={() => openSection('audit')}><span><NavIcon d={NAV_ICONS.audit} /></span>操作记录</button>
        </div>
      </aside>
      <div className="bank-workspace">
        <header className="bank-topbar">
          <div><BeijingClock /><h1 className="workspace-label" id="workspace-title" tabIndex={-1}>{desktopLayout && workbenchCovered ? 'NOVA 银行智能体' : appView === 'thirdParty' ? '生活服务' : ({home:'财务概览',transfer:'转账与收款',insights:'账单洞察',cards:'卡片管理',subscriptions:'订阅管理',wealth:'理财',audit:'操作记录'} as Record<BankingSection,string>)[bankingSection]}</h1>{desktopLayout && workbenchCovered && visibleReference && <small className="nova-reference-context">参考工作台：{visibleReference}</small>}</div>
          <div className="top-actions">
            <div className="nova-header-slot" ref={setNovaControls} />
            <button type="button" className="toolbar-round toolbar-support"
              onClick={() => {
                setAgentOpen(true);
                setNovaPrompts(items => items.some(item => item.supportButton) ? items : [...items, {
                  id: newId(), userId: user.user_id, text: '人工客服', context: { version: 1, page: 'home' }, supportButton: true,
                }]);
              }}
              aria-label="人工客服" title="人工客服"><ToolbarIcon name="headset" /></button>
            <button id="nova-toggle" className="toolbar-round" type="button" aria-expanded={novaIsOpen}
              aria-controls="nova-panel" aria-label={novaToggleLabel} title={novaToggleLabel} onClick={switchAgentMode}>
              <ToolbarIcon name={novaIsOpen ? 'collapse' : 'expand'} />
            </button>
            <AccountMenu key={user.user_id} name={user.name} bound={totpEnabled} busy={isActing}
              onEnroll={openEnroll} onLogout={signOut} />
          </div>
        </header>
        <div className="global-notices">
          <SecurityNotice userId={user.user_id} />
          {status && !notice.dismissed && !(appView === 'banking' && bankingSection === 'subscriptions') &&
            <GlobalNotice dismissLabel="关闭操作提示" onDismiss={() => setNotice({ ...notice, dismissed: true })}>
              {status}
            </GlobalNotice>}
        </div>
        <div className="workspace-content" ref={setWorkbenchInert}>
        <ContentBoundary key={appView === 'thirdParty' ? appView : bankingSection} fallback={<WorkspaceUnavailable />}>
        {appView==='banking'&&bankingSection==='wealth'&&import.meta.env.DEV&&import.meta.env.VITE_B6_BROWSER_TEST==='true'&&<p className="notice" role="status">B6 理财验收环境 · 固定方案与独立账户</p>}
        {appView === 'thirdParty' ? <Suspense fallback={<section className="card"><p>正在加载第三方服务…</p></section>}>
          <ThirdPartyServices requestedTab={manualService} onContextChange={updateThirdPartyPageContext} revision={bankRevision} onGoBank={goToBankPayment}
            calendar={{ accounts, onFundsChanged: () => { void load(); }, onGoTransfer: () => openTransfer('transfer', true),
              onDispatch: dispatchScheduledTask, focusRequest: scheduledFocus, onFocused: clearScheduledFocus }} />
        </Suspense> : <>
        {bankingSection === 'home' && <><FinancialOverview key={user.user_id} userId={user.user_id} revision={bankRevision} accounts={accounts} subscriptions={subscriptions} loading={overviewLoading} error={overviewError} onRetry={() => void load()} assetSummary={assetSummary} onNavigate={openSection} onTransfer={openTransfer} />
    <section className="card transfer-ledger overview-ledger" id="overview-ledger" tabIndex={-1}><div className="transfer-heading"><h2>最近流水</h2>{transactions.length > 0 && <small>共 {transactions.length} 笔</small>}</div>
      {transactions.length === 0 ? <p className="hint">暂无流水</p> : <>
        <div className="ledger-table-wrap"><table className="ledger-table"><thead><tr><th>时间</th><th>类型</th><th>对方 · 备注</th><th className="r">金额</th><th>状态</th></tr></thead>
          <tbody>{ledgerRows.map(tx => {
            const outgoing = isOutgoing(tx.type);
            const [statusLabel, tone] = transactionStatus(tx.status);
            return <tr key={tx.tx_id}>
              <td className="ledger-time">{beijingTime(tx.timestamp).slice(0, 16)}</td>
              <td>{transactionTypeLabel(tx.type)}</td>
              <td>{counterpartyLabel(tx.counterparty)}{tx.note && <small> · {tx.note}</small>}</td>
              <td className={`r ledger-amount ${tx.status !== 'completed' ? 'pending' : outgoing ? 'out' : 'in'}`}>{outgoing ? '' : '+'}{formatYuan(outgoing ? -tx.amount : tx.amount)}</td>
              <td><span className={`ledger-status ledger-status-${tone}`}>{statusLabel}</span></td>
            </tr>;
          })}</tbody></table></div>
        {ledgerPages > 1 && <nav className="ledger-pager" aria-label="流水翻页"><button type="button" className="secondary" disabled={ledgerPageIndex === 0} onClick={() => setLedgerPage(ledgerPageIndex - 1)}>上一页</button><span>第 {ledgerPageIndex + 1} / {ledgerPages} 页</span><button type="button" className="secondary" disabled={ledgerPageIndex >= ledgerPages - 1} onClick={() => setLedgerPage(ledgerPageIndex + 1)}>下一页</button></nav>}
      </>}
    </section>
        </>}
        {bankingSection === 'wealth' && (showWealthPreview||workspaceReady!==user.user_id) && <AssetSummaryCard {...assetSummary} onRefresh={assetSummary.refresh} variant="compact" />}
        {bankingSection === 'wealth' && showWealthPreview && PortfolioConsumerPreview && <Suspense fallback={<section className="card">正在加载开发预览…</section>}><PortfolioConsumerPreview onReturn={()=>setShowWealthPreview(false)} accounts={accounts} revision={bankRevision} onActivity={load} userId={user.user_id} /></Suspense>}
        {bankingSection === 'wealth' && !showWealthPreview && <>{wealthConsumerPreviewEnabled&&<button className="secondary" onClick={()=>setShowWealthPreview(true)}>返回理财开发预览（保留输入）</button>}<Suspense fallback={<section className="card"><p>正在加载理财模拟…</p></section>}>{workspaceReady===user.user_id?<Wealth key={user.user_id} assetSummary={assetSummary} userId={user.user_id} accounts={accounts} revision={bankRevision} onActivity={load} />:<section className="card">{workspaceError?<><p role="alert">{workspaceError}</p><button onClick={()=>{workspaceBoot.current=null;setWorkspaceRetry(n=>n+1);}}>重新开启操作轮次</button></>:<p role="status">正在开启新的理财操作轮次…</p>}</section>}</Suspense></>}
        {bankingSection === 'audit' && <Suspense fallback={<section className="card"><p>正在加载操作记录…</p></section>}><Audit key={user.user_id} /></Suspense>}
        {bankingSection === 'insights' && <><Suspense fallback={<section className="card"><p>正在加载账单分析…</p></section>}><BillAnalysis navigation={billNavigation} key={user.user_id} accounts={accounts} revision={bankRevision} onViewCashflows={() => openSection('home','overview-ledger')} onContextChange={updateBillPageContext} onManageSubscription={reviewBillSubscription} /></Suspense></>}

        {bankingSection === 'transfer' && <div className="transfers-page">
          <section className="transfer-board">
            <div className="card transfer-workspace">
              <WorkspaceTabs id="payments" label="转账与收款" items={transferTabs} value={transferTab} onChange={setTransferTab} />
              <section className="transfer-panel" role="tabpanel" id="payments-panel-transfer" aria-labelledby="payments-tab-transfer" hidden={transferTab !== 'transfer'}>
      <div className="transfer-compose-stack"><div className="transfer-compose"><div hidden={reviewHandoff}><div className="transfer-heading"><h2 id="transfer-focus-form" tabIndex={-1}>新建转账</h2></div>
      <div className="transfer-form transfer-recipient-section">
        <label className="span-2">付款账户<select value={fromAccount} onChange={e => setFromAccount(e.target.value)}>{transferPayers.map(a => <option value={a.account_id} key={a.account_id}>{payerOption(a)}</option>)}</select></label>
        <div className="span-2 transfer-recipient-actions">
          <div className="transfer-heading-actions transfer-text-actions">
            <button type="button" className="secondary" aria-expanded={recipientPanel === 'people'} aria-controls="transfer-recipient-panel" onClick={() => setRecipientPanel(current => current === 'people' ? null : 'people')}>选择收款人</button>
            <button type="button" className="secondary" aria-expanded={recipientPanel === 'settings'} aria-controls="transfer-recipient-panel" onClick={() => setRecipientPanel(current => current === 'settings' ? null : 'settings')}>管理</button>
          </div>
        </div>
      </div>
      <div id="transfer-recipient-panel" hidden={!recipientPanel}>
        {recipientPanel && <TransferContacts key={user.user_id + ':' + recipientPanel} userId={user.user_id} mode={recipientPanel} onChoose={chooseTransferRecipient} onChanged={load} />}
      </div>
      <form className="transfer-form" onSubmit={submitTransfer} noValidate>
        <label className="span-2">收款人户名或备注名<input maxLength={64} value={recipientName} onChange={e => { setRecipientName(e.target.value); setRecipientAccountIds({ card: '', phone: '' }); }} placeholder="输入真实户名或已保存的备注名" /></label>
        <div className="span-2 transfer-field">
          <div className="transfer-field-head"><span>收款账户</span><div className="transfer-segmented" role="group" aria-label="收款账户类型">{(['phone', 'card'] as const).map(mode => <button type="button" key={mode} aria-pressed={recipientMode === mode} onClick={() => setRecipientMode(mode)}>{mode === 'phone' ? '手机号' : '银行卡号'}</button>)}</div></div>
          <input aria-label={recipientMode === 'card' ? '银行卡号' : '手机号'} inputMode="numeric" autoComplete="off" value={recipientNumbers[recipientMode]} onChange={e => { setRecipientNumbers(current => ({ ...current, [recipientMode]: e.target.value })); setRecipientAccountIds(current => ({ ...current, [recipientMode]: '' })); }} placeholder={recipientMode === 'card' ? '完整的模拟银行卡号；用已保存的备注名时可留空' : '完整手机号'} />
        </div>
        <label>金额（元）<input inputMode="decimal" value={amount} placeholder="0.00" onChange={e => setAmount(e.target.value)} /></label>
        <label>备注（可选）<input maxLength={256} value={note} onChange={e => setNote(e.target.value)} /></label>
        <div className="span-2 transfer-field">
          <TransferTiming mode={transferMode} onModeChange={setTransferMode}
            scheduledAt={scheduledAt} onScheduledAtChange={setScheduledAt} scheduleId="transfer-focus-scheduled"
            scheduleHint="按北京时间执行。确认时会锁定转账金额。" />
        </div>
        {transferError && <p className="error span-2" role="alert">{transferError}</p>}
        <div className="span-2 transfer-submit"><button disabled={!fromAccount || isActing}>{isActing ? '正在生成…' : '核对转账'}</button></div>
      </form>

        </div>
        {!linkedPaymentTask && transferTask}
        {reviewHandoff && <button type="button" className="secondary transfer-new-draft"
          onClick={() => { setHandoffTransferId(undefined); setTransferFocus('form'); }}>打开转账表单</button>}
      </div></div>

              </section>
              <section className="transfer-panel" role="tabpanel" id="payments-panel-collection" aria-labelledby="payments-tab-collection" hidden={transferTab !== 'collection'}>
<div className="transfer-request-create"><h2 id="transfer-focus-collection" tabIndex={-1}>发起收款</h2><form className="transfer-form" onSubmit={submitPaymentRequest} noValidate>
        <div className="span-2 transfer-field"><span className="transfer-field-label">向谁收款（可多选）</span>
          {requestRecipients.length === 0 ? <p className="hint">暂无联系人</p> : <div className="payer-list" role="group" aria-label="付款人">{requestRecipients.map(r => <label className="payer-option" key={r.user_id}><input type="checkbox" checked={requestPayerIds.includes(r.user_id)} onChange={e => setRequestPayerIds(ids => e.target.checked ? [...ids, r.user_id] : ids.filter(id => id !== r.user_id))} /><span><strong>{r.label}{r.label !== r.name ? `（${r.name}）` : ''}</strong><small>{r.number}</small></span></label>)}</div>}
        </div>
        <label>收款账户<select value={requestAccountId} onChange={e => setRequestAccountId(e.target.value)}>{accounts.map(a => <option value={a.account_id} key={a.account_id}>{accountName(a.account_type)} {maskCard(a.card_number)}</option>)}</select></label>
        <label>{splitEqually ? 'AA 总金额（元）' : '每人金额（元）'}<input inputMode="decimal" value={requestAmount} placeholder="0.00" onChange={e => setRequestAmount(e.target.value)} /></label>
        <label className="span-2"><input type="checkbox" checked={splitEqually} onChange={e => setSplitEqually(e.target.checked)} />AA 均分：按人数平分总金额</label>
        <label className="span-2">备注（可选）<input maxLength={256} value={requestNote} onChange={e => setRequestNote(e.target.value)} /></label>
        {requestPayerIds.length > 0 && requestFen > 0 && <p className={`span-2 ${splitEqually && !splitIsExact ? 'error' : 'notice'}`}>{splitEqually && !splitIsExact ? '这个金额无法精确均分到分，请调整金额。' : `向 ${requestPayerIds.length} 人各收 ${formatFen(perPersonFen)}，合计 ${formatFen(requestTotalFen)}。`}</p>}
        {requestError && <p className="error span-2" role="alert">{requestError}</p>}
        <button className="span-2 transfer-wide-button" disabled={requestPayerIds.length === 0 || !requestAccountId || (splitEqually && !splitIsExact) || isActing}>{isActing ? '正在发出…' : '发出收款申请'}</button>
      </form>
          <details className="add-contact-details"><summary>＋ 添加联系人</summary><AddContactForm onAdded={load} /></details>
      </div>

              </section>
              <section className="transfer-panel" role="tabpanel" id="payments-panel-requests" aria-labelledby="payments-tab-requests" hidden={transferTab !== 'requests'}>
<div className="transfer-request-list" id="payment-requests" tabIndex={-1}><h2>收款申请</h2>{paymentRequests.some(request => ['PENDING', 'ACCEPTED'].includes(request.status) && request.payer_user_id === user.user_id) && <label>付款账户<select value={fromAccount} onChange={e => setFromAccount(e.target.value)}>{transferPayers.map(a => <option value={a.account_id} key={a.account_id}>{a.card_number}（{formatYuan(a.balance)}）</option>)}</select></label>}{overviewError && paymentRequests.length === 0 ? <p role="alert">{overviewError}</p> : overviewLoading && paymentRequests.length === 0 ? <p role="status">正在读取收款申请…</p> : paymentRequests.length === 0 ? <p className="hint">暂无收款申请</p> : <ul className="history">{paymentRequests.map(request => {
        const incoming = request.payer_user_id === user.user_id;
        const canPay = incoming && ['PENDING', 'ACCEPTED'].includes(request.status);
        return <li id={'payment-request-'+request.payment_request_id} className={highlightedPaymentRequest === request.payment_request_id || handoffPaymentRequests.includes(request.payment_request_id) ? 'payment-request-highlight' : ''} key={request.payment_request_id} tabIndex={-1}><span>{incoming ? `${request.requester_name} 向你收款` : `向 ${request.payer_name} 收款`} {request.note && `· ${request.note}`}<small>{paymentRequestStatus[request.status] ?? request.status} · {beijingTime(request.created_at)}</small></span><strong>{formatYuan(request.amount)}</strong>{(linkedPaymentTask?.requestId !== request.payment_request_id || activeTask?.phase === 'FINISHED') && (canPay || request.status === 'PENDING') && <div className="confirm">{canPay ? <><button disabled={isActing} onClick={() => actOnPaymentRequest(request, 'accept')}>{request.status === 'ACCEPTED' ? '继续付款' : '核对付款'}</button>{request.status === 'PENDING' && <button className="secondary" disabled={isActing} onClick={() => actOnPaymentRequest(request, 'reject')}>拒绝</button>}</> : <button className="secondary" disabled={isActing} onClick={() => actOnPaymentRequest(request, 'cancel')}>取消</button>}</div>}{linkedPaymentTask?.requestId === request.payment_request_id && transferTask}</li>;
      })}</ul>}</div>

              </section>
              <section className="transfer-panel" role="tabpanel" id="payments-panel-contacts" aria-labelledby="payments-tab-contacts" hidden={transferTab !== 'contacts'}>
                {transferTab === 'contacts' && <ContactManager key={user.user_id} userId={user.user_id} onChanged={load} onTransfer={choice => { setTransferTab('transfer'); chooseTransferRecipient(choice); }} />}
              </section>
            </div>
      <div className="card transfer-accounts"><h2>我的账户</h2>{overviewError && <p role="alert">{overviewError} <button type="button" className="secondary" onClick={() => void load()}>重试</button></p>}{overviewLoading && !accounts.length && <p role="status">正在读取账户…</p>}{accounts.map(a => <div className="account" key={a.account_id}><span>{accountName(a.account_type)} · {a.card_number}</span>{a.transfer_card_number && <small>模拟收款卡号：{a.transfer_card_number}</small>}<strong>{formatYuan(a.balance)}</strong>{a.available_fen != null && <small>可用 {formatYuan((a.available_fen / 100))} · 占款 {formatYuan(((a.held_fen || 0) / 100))}</small>}<small>今日已转 {formatYuan(a.daily_transfer_used)} / {formatYuan(a.daily_transfer_limit)}</small></div>)}</div>
          </section>
        </div>}
    {bankingSection === 'cards' && <><Suspense fallback={<section className="card"><p>正在加载卡片管理…</p></section>}><CardManagement key={user.user_id} accounts={accounts} revision={bankRevision} onActivity={load} selectedCardId={selectedCardId} onSelectCard={setSelectedCardId} pendingOperationId={pendingCardOperationId} onPendingHandled={() => setPendingCardOperationId(undefined)} /></Suspense></>}
    {bankingSection === 'subscriptions' && <SubscriptionWorkspace subscriptions={subscriptions} loading={overviewLoading} error={overviewError} onRetry={() => void load()}
      focusId={subscriptionFocusId} focusEnabled={!agentExpanded && appView === 'banking'} onFocused={() => setSubscriptionFocusId(undefined)}
      renderSubscription={(subscription, highlighted) => {
        const active = subscription.status === 'ACTIVE';
        const confirming = pendingSubscription?.subscription_id === subscription.subscription_id || pendingChargeSubscription?.subscription_id === subscription.subscription_id;
        const operationError = subscriptionError?.id === subscription.subscription_id ? subscriptionError.message : undefined;
        return <li key={subscription.subscription_id} id={'subscription-' + subscription.subscription_id} tabIndex={-1} className={[selectedSubscriptionId === subscription.subscription_id ? 'nova-selected-row' : '', highlighted ? 'subscription-date-selected' : '', confirming ? 'subscription-confirming' : ''].join(' ')}><div className="subscription-face" aria-hidden={confirming || undefined} {...(confirming ? { inert: '' } : {})}><span className="subscription-monogram" aria-hidden="true">{subscription.merchant_name.slice(0, 1)}</span><span className="subscription-info"><strong>{subscription.merchant_name}</strong><b className="subscription-price">{formatYuan(subscription.amount)}<small> / 月</small></b><small>扣费账户：{subscription.debit_account_label}</small><small>{active ? `计划扣费：${beijingTime(subscription.next_charge_at)}` : `已于 ${subscription.cancelled_at ? beijingTime(subscription.cancelled_at) : '-'} 取消`}</small>{subscription.source_transaction_id && <small>识别依据：已有历史扣费</small>}</span><div className="subscription-action"><strong className={active ? 'in' : 'hint'}>{active ? '生效中' : '已取消'}</strong>{active ? <><button disabled={isActing} onClick={() => { setPendingSubscription(null); setPendingChargeSubscription(subscription); setSubscriptionChargeId(newId()); }}>模拟扣费</button><button className="secondary" disabled={isActing} onClick={() => void beginSubscriptionCancellation(subscription)}>取消订阅</button></> : <button className="secondary" disabled={isActing} onClick={() => restoreSubscriptionForTesting(subscription)}>恢复订阅（测试专用）</button>}</div></div>{confirming && <SubscriptionConfirmation label={`${subscription.merchant_name}操作确认`} returnFocusLabel={pendingSubscription?.subscription_id === subscription.subscription_id ? '取消订阅' : '模拟扣费'} busy={isActing} onBack={() => { setPendingSubscription(null); setSubscriptionCancellationToken(''); setPendingChargeSubscription(null); setSubscriptionChargeId(''); setSubscriptionError(null); }}>
      {pendingSubscription?.subscription_id === subscription.subscription_id && <div className="subscription-confirm">
        <SubscriptionCancellationConfirmation subscription={pendingSubscription} />
        <div className="confirm"><button className="secondary" disabled={isActing} onClick={() => { setPendingSubscription(null); setSubscriptionCancellationToken(''); }}>返回</button><button disabled={isActing || !subscriptionCancellationToken} onClick={confirmSubscriptionCancellation}>{isActing ? (subscriptionCancellationToken ? '正在取消…' : '正在核对…') : '确认取消'}</button></div>
      </div>}
      {pendingChargeSubscription?.subscription_id === subscription.subscription_id && <div className="subscription-confirm">
        <section className="confirmation-summary" aria-label="模拟扣费核对">
          <ConfirmationHeading title={pendingChargeSubscription.merchant_name} label="模拟扣费" amount={formatYuan(pendingChargeSubscription.amount)} amountLabel="本期金额" />
          <ConfirmationFields fields={[
            { label: '扣费账户', value: pendingChargeSubscription.debit_account_label },
            { label: '计划扣费（北京时间）', value: beijingTime(pendingChargeSubscription.next_charge_at) },
          ]} />
          <p className="confirmation-meta">从演示账户扣除本期金额，下次扣费日顺延一个月。</p>
        </section>
        <div className="confirm"><button className="secondary" disabled={isActing} onClick={() => { setPendingChargeSubscription(null); setSubscriptionChargeId(''); }}>返回</button><button disabled={isActing} onClick={confirmSubscriptionCharge}>{isActing ? '正在扣费…' : '确认模拟扣费'}</button></div>
      </div>}
{operationError && <p className="subscription-operation-error" role="alert">{operationError}</p>}</SubscriptionConfirmation>}{operationError && !confirming && <p className="subscription-operation-error" role="alert">{operationError}</p>}</li>;

      }} />}
    </>}
        </ContentBoundary>
        </div>
      </div>
    </div>
    <NovaChat prepareLogoutRef={prepareNovaLogout} onBillNavigate={target=>{openSection('insights', false, () => setBillNavigation({id:crypto.randomUUID(),target}));}} promptRequest={novaPrompts[0]} onPromptHandled={id => setNovaPrompts(items => items.filter(item => item.id !== id))} headerControls={desktopLayout?novaControls:null} pageContext={appView === 'thirdParty' ? thirdPartyPageContext : bankingSection === 'insights' ? billPageContext : bankingSection === 'cards' ? { version: 1, page: 'cards', cards: { selected_card_id: selectedCardId } } : bankingSection === 'subscriptions' ? { version: 1, page: 'subscriptions', subscriptions: { selected_subscription_id: activeSubscriptions.some(s => s.subscription_id === selectedSubscriptionId) ? selectedSubscriptionId : undefined } } : { version: 1, page: bankingSection === 'audit' ? 'home' : bankingSection }} key={user.user_id} name={user.name} userId={user.user_id} open={agentOpen} onClose={() => showWorkbench()} onNavigate={section => section === 'services' ? openServices() : openSection(section)} onScheduledNavigate={openServices} onReviewCardOperation={reviewCardOperation} onTransferActivity={() => { void load(); }} />
    {mfaOpen && activeTask && <VerificationDialog purpose="transfer" referenceId={activeTask.task_id}
      factor={mfaFactor} onFactor={setMfaFactor} code={mfaCode} onCode={setMfaCode} disabled={isActing} error={mfaError}
      summary={<ConfirmationHeading title={confirmationCard?.recipient_name || '付款金额'}
        label={confirmationCard?.recipient_name ? '收款人' : undefined} amount={formatYuan(confirmationCard?.amount ?? activeTask.operation.amount)} />}
      onSubmit={submitMfa} onDismiss={() => { setMfaOpen(false); setMfaCode(''); }} />}
    {authenticatorInfoOpen && <Modal onClick={() => setAuthenticatorInfoOpen(false)} onDismiss={() => setAuthenticatorInfoOpen(false)}>
      <div className="card" role="dialog" aria-modal="true" aria-labelledby="authenticator-title" style={{ width: 400, maxWidth: '90vw' }} onClick={e => e.stopPropagation()}>
        <h2 id="authenticator-title">已绑定验证器</h2>
        <p className="hint">需要身份验证时，请打开现有验证器查看验证码。此页面只支持首次绑定。</p>
        <div className="confirm">
          <button onClick={() => setAuthenticatorInfoOpen(false)}>知道了</button>
        </div>
      </div>
    </Modal>}
    {enrollOpen && enrollData && <Modal role="dialog" aria-modal="true" aria-label="绑定验证器"
      onDismiss={() => { setEnrollOpen(false); setEnrollData(null); setEnrollCode(''); }} dismissDisabled={isActing}
      onClick={() => { if (!isActing) { setEnrollOpen(false); setEnrollData(null); setEnrollCode(''); } }}>
      <div className="card authenticator-enrollment" style={{ width: 400, maxWidth: '90vw' }} onClick={e => e.stopPropagation()}>
        <h2>🔐 绑定验证器</h2>
        <p className="hint">请使用 Google Authenticator 或其他OTP验证器扫描二维码，或手动输入下方密钥，输入六位验证码完成绑定。</p>
        <div style={{ textAlign: 'center' }}><img src={enrollData.qr_data_uri} alt="TOTP 二维码" style={{ width: 200, height: 200 }} /></div>
        <p className="hint enrollment-key"><code>{enrollData.secret}</code></p>
        <input inputMode="numeric" maxLength={6} value={enrollCode} placeholder="输入 App 显示的 6 位验证码" onChange={e => setEnrollCode(e.target.value.replace(/\D/g, '').slice(0, 6))} onKeyDown={e => e.key === 'Enter' && submitEnroll()} />
        <div className="confirm">
          <button className="secondary" disabled={isActing} onClick={() => { setEnrollOpen(false); setEnrollData(null); setEnrollCode(''); }}>取消</button>
          <button disabled={isActing || enrollCode.length !== 6} onClick={submitEnroll}>{isActing ? '绑定中…' : '确认绑定'}</button>
        </div>
      </div>
    </Modal>}
  </main>;
}

export default App;
