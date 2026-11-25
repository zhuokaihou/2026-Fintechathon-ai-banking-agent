import { Children, isValidElement, type CSSProperties, type ReactElement, type ReactNode } from 'react';
import './novaResultTable.css';

export function NovaResultTable({ children, label = '回答数据表格', className = '' }: {
  children: ReactNode;
  label?: string;
  className?: string;
}) {
  return <div className={`nova-table-scroll ${className}`} role="region" aria-label={label} tabIndex={0}>
    <table>{children}</table>
  </div>;
}

type TableElement = ReactElement<{ children?: ReactNode; style?: CSSProperties }>;
type ColumnRole = 'subject' | 'metadata' | 'amount' | 'number' | 'status' | 'detail';

// Match display headers only. Unfamiliar headings retain their original columns.
const transactionSubjects = [
  '对方', '对手方', '交易对手', '交易对象', '对方·备注', '对方／备注', '对方/备注',
  '对方／商户', '对方/商户', '商户', '商户名称', '收款人', '付款人', '交易描述',
];
const subjects = new Set([
  ...transactionSubjects, '联系人',
  '产品名称', '基金名称', '产品', '基金', '账户名称', '账户', '卡片', '银行卡',
  '商品名称', '商品', '订单名称', '订单', '订阅名称', '订阅', '服务名称', '服务',
  '事件名称', '事件', '日程', '任务描述', '任务', '描述', '名称', 'Description', 'Name',
]);
const timeMetadata = new Set([
  '日期', '时间', '日期时间', '交易时间', '交易日期', '发生时间', '记账时间', '到账时间',
  '创建时间', '创建日期', '下单时间', '扣款时间', '到期时间', '执行时间', '开始时间', '结束时间',
  '更新时间', 'Date', 'Time', 'Date/Time',
]);
const metadata = new Set([
  ...timeMetadata, '备注', '交易备注', '交易类型', '摘要', '订单编号', '订单号', '基金代码', '产品代码', '账户尾号', '卡号尾号', 'Note',
]);
const amounts = new Set([
  '金额', '交易金额', '订单金额', '转账金额', '扣款金额', '余额', '账户余额', '可用余额', '可用资金',
  '市值', '持仓市值', '起购金额', '收入', '支出', '入账', '出账', '收款', '付款', '退款', '收益',
  '累计收益', '持仓收益', '昨日收益', '本金', '手续费', 'Withdrawals', 'Deposits', 'Balance', 'Amount',
]);
const numbers = new Set(['份额', '数量', '笔数', '净值', '收益率', '涨跌幅', '最大回撤', '波动率', '夏普比率', '近一年夏普比率', '费率', '占比']);
const statuses = new Set(['状态', '交易状态', '付款状态', '订单状态', '任务状态', 'Status']);
const metadataQualifiers = new Set(['北京', '北京时间', '日期', '本地时间', '设备本地时间']);

function tableElements(children: ReactNode, tag: string): TableElement[] | undefined {
  const elements = Children.toArray(children).filter(node => typeof node !== 'string' || node.trim());
  return elements.every(node => isValidElement(node) && node.type === tag) ? elements as TableElement[] : undefined;
}

function cellText(content: ReactNode): string {
  return Children.toArray(content).map(item => {
    if (typeof item === 'string' || typeof item === 'number') return String(item);
    return isValidElement<{ children?: ReactNode }>(item) ? cellText(item.props.children) : '';
  }).join('');
}

function columnRole(label: string, alignment?: CSSProperties['textAlign']): ColumnRole {
  const qualifier = label.match(/[（(]([^()（）]+)[）)]$/);
  const base = qualifier ? label.slice(0, qualifier.index) : label;
  if (subjects.has(label)) return 'subject';
  if (metadata.has(label) || (qualifier && metadataQualifiers.has(qualifier[1]) && metadata.has(base))) return 'metadata';
  if (statuses.has(label)) return 'status';
  if (amounts.has(base)) return 'amount';
  if (numbers.has(base) || alignment === 'right') return 'number';
  return 'detail';
}

export function NovaMarkdownTable({ children, hasVerifiedTransactions = false }: { children?: ReactNode; hasVerifiedTransactions?: boolean }) {
  const sections = Children.toArray(children).filter(isValidElement<TableElement['props']>);
  const header = tableElements(sections.find(section => section.type === 'thead')?.props.children, 'tr');
  const columns = tableElements(header?.[0]?.props.children, 'th');
  const body = tableElements(sections.find(section => section.type === 'tbody')?.props.children, 'tr');
  const rows = body?.map(row => tableElements(row.props.children, 'td'));
  if (sections.length !== 2 || header?.length !== 1 || !columns?.length || !rows ||
    !rows.every((row): row is TableElement[] => row?.length === columns.length)) {
    return <NovaResultTable>{children}</NovaResultTable>;
  }

  const labels = columns.map(col => cellText(col.props.children).replace(/\s/g, ''));
  const roles = columns.map((col, i) => columnRole(labels[i], col.props.style?.textAlign));
  const subject = roles.indexOf('subject');
  const transaction = transactionSubjects.includes(labels[subject]) && roles.includes('amount');
  const metas = subject < 0 ? [] : roles.flatMap((role, index) =>
    role === 'metadata' || (transaction && labels[index] === '类型') ? [index] : []);
  const rowHeading = subject < 0 ? 0 : subject;
  const visibleColumns = columns.map((_, i) => i).filter(i => !metas.includes(i));
  const alignment = (cell: TableElement, i: number) => roles[i] === 'amount' || roles[i] === 'number' ? undefined : cell.props.style;

  const table = <NovaResultTable>
    <thead><tr>{visibleColumns.map(i => <th key={i} scope="col" data-column={roles[i]} style={alignment(columns[i], i)}>
      {columns[i].props.children}
    </th>)}</tr></thead>
    <tbody>{rows.map((row, index) => <tr key={index}>{visibleColumns.map(i => {
      const cell = row[i];
      if (i === rowHeading) return <th key={i} scope="row" className="nova-result-subject" data-column={roles[i]} style={alignment(cell, i)}>
        <span className="nova-result-name">{cell.props.children}</span>
        {metas.length > 0 && <div className="nova-result-metadata">
          {metas.map(m => row[m].props.children == null || row[m].props.children === '' ? null : <span key={m}>
            <span className="nova-result-label">{columns[m].props.children}</span> {row[m].props.children}
          </span>)}
        </div>}
      </th>;
      return <td key={i} data-column={roles[i]} style={alignment(cell, i)}>
        {roles[i] === 'status' && cell.props.children ? <span className="nova-result-status">{cell.props.children}</span> : cell.props.children}
      </td>;
    })}</tr>)}</tbody>
  </NovaResultTable>;
  const isLedger = transaction && metas.some(index => timeMetadata.has(labels[index].split(/[（(]/, 1)[0]));
  return hasVerifiedTransactions && isLedger
    ? <details className="nova-result-evidence"><summary>查看原回复的流水表</summary>{table}</details>
    : table;
}
