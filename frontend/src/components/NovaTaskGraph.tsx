import { useId, useState } from 'react';
import type { NovaTaskGraph as Graph, NovaTaskGraphNode } from '../services/nova';
import type { LinkedTaskCard } from './NovaTaskPresentation';
import './novaTaskGraph.css';

const KIND: Record<NovaTaskGraphNode['kind'], string> = {
  query: '查询', prepare: '准备任务卡', answer: '分析回答', clarify: '向你确认',
};
const STATE: Record<Graph['state'], string> = {
  planned: '规划中', completed: '已完成', waiting_user: '等待你确认', failed: '部分步骤失败',
  cancelled: '已取消', partially_cancelled: '部分已取消', incomplete: '部分步骤未完成',
};
const STATUS: Record<NovaTaskGraphNode['status'], string> = {
  planned: '', done: '已完成', waiting_user: '待你确认', cancelled: '已取消', failed: '失败',
  skipped: '已跳过', blocked: '等待前置步骤', not_started: '未开始',
};
const W = 148, H = 64, GAP_X = 14, GAP_Y = 34, PAD = 8, LANE_GAP = 28, LANE_HEAD = 24;
const ORDINAL = ['①', '②', '③', '④', '⑤', '⑥', '⑦', '⑧', '⑨', '⑩'];

type Placed = { graph: Graph; node: NovaTaskGraphNode; x: number; y: number };
type Lane = { graph: Graph; x: number; width: number };

/** 每张图按依赖层级自上而下排列，多张图在同一画布上从左到右并排成泳道。 */
function layout(graphs: Graph[], laned: boolean) {
  const top = laned ? LANE_HEAD : 0;
  const lanes: Lane[] = [], placed = new Map<string, Placed>();
  let cursor = PAD, height = 0;
  for (const graph of graphs) {
    const rows = new Map<number, NovaTaskGraphNode[]>();
    for (const node of graph.nodes) rows.set(node.level, [...(rows.get(node.level) ?? []), node]);
    const levels = [...rows.keys()].sort((a, b) => a - b);
    const widest = Math.max(1, ...[...rows.values()].map(row => row.length));
    const width = widest * W + (widest - 1) * GAP_X;
    levels.forEach((level, depth) => {
      const row = rows.get(level)!;
      const offset = (width - (row.length * W + (row.length - 1) * GAP_X)) / 2;
      row.forEach((node, index) => placed.set(key(graph, node.id),
        { graph, node, x: cursor + offset + index * (W + GAP_X), y: PAD + top + depth * (H + GAP_Y) }));
    });
    lanes.push({ graph, x: cursor, width });
    height = Math.max(height, PAD * 2 + top + levels.length * H + Math.max(0, levels.length - 1) * GAP_Y);
    cursor += width + LANE_GAP;
  }
  return { lanes, placed, width: cursor - LANE_GAP + PAD, height };
}
const key = (graph: Graph, nodeId: string) => `${graph.graph_id}:${nodeId}`;

/** 多张图的总体状态：有待确认/失败优先提示，全部一致时直接显示该状态。 */
function overall(graphs: Graph[]): Graph['state'] {
  const states = new Set(graphs.map(graph => graph.state));
  if (states.size === 1) return graphs[0].state;
  for (const state of ['waiting_user', 'failed', 'planned', 'incomplete'] as const) if (states.has(state)) return state;
  return states.has('cancelled') || states.has('partially_cancelled') ? 'partially_cancelled' : 'completed';
}

/** 任务图只定位真实关联的卡片，业务办理仍在原卡片内完成。 */
export default function NovaTaskGraph({ graphs, streaming, linkedCards, onRevealCard }: {
  graphs: Graph[];
  streaming?: boolean;
  linkedCards: (ids: readonly string[]) => LinkedTaskCard[];
  onRevealCard: (key: string) => void;
}) {
  const [open, setOpen] = useState(Boolean(streaming) || graphs.some(graph => graph.state === 'waiting_user'));
  const [selected, setSelected] = useState<string | null>(null);
  const markerId = `nova-graph-arrow-${useId()}`;
  if (!graphs.length) return null;
  const laned = graphs.length > 1;
  const { lanes, placed, width, height } = layout(graphs, laned);
  const detail = selected ? placed.get(selected) : undefined;
  const total = graphs.reduce((sum, graph) => sum + graph.nodes.length, 0);
  const changed = graphs.reduce((sum, graph) => sum + graph.nodes.filter(node => node.changed).length, 0);
  const state = overall(graphs);
  const done = graphs.filter(graph => graph.state === 'completed').length;
  const single = graphs[0];
  // 同一轮新建的多张图共用该轮的规划说明，内容相同时只显示一次。
  const reasons = [...new Set(graphs.map(graph => graph.rationale?.trim()).filter(Boolean))];
  const sharedReason = laned && reasons.length === 1 ? reasons[0] : undefined;
  const waitingCards = linkedCards(graphs.flatMap(graph => graph.nodes
    .filter(node => node.status === 'waiting_user').flatMap(node => node.task_ids ?? [])));
  const detailCards = detail ? linkedCards(detail.node.task_ids ?? []) : [];
  const cardButton = (card: LinkedTaskCard) => <button type="button" key={card.key}
    onClick={() => onRevealCard(card.key)}>{card.label}<span aria-hidden="true">↗</span></button>;

  return <details className={`nova-task-graph${changed && changed < total ? ' has-changes' : ''}`} open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary>
      <span>任务规划 · {laned ? `${graphs.length} 个任务 · 共 ` : ''}{total} 步{!laned && single.version > 1 ? ` · 第 ${single.version} 版` : ''}{changed && changed < total ? ` · 本轮更新 ${changed} 步` : ''}</span>
      <span className={`nova-task-graph-outcome is-${state}`}>{laned && state !== 'completed' && done ? `已完成 ${done}/${graphs.length} · ` : ''}{STATE[state] ?? state}</span>
    </summary>
    {waitingCards.length > 0 && <div className="nova-task-graph-actions" aria-label="需要本人办理的任务卡">
      <span>继续办理</span>{waitingCards.map(cardButton)}
    </div>}
    {sharedReason
      ? <p className="nova-task-graph-rationale">{sharedReason}</p>
      : laned
      ? graphs.some(graph => graph.rationale) && <ol className="nova-task-graph-rationale is-list">
        {graphs.map((graph, index) => graph.rationale && <li key={graph.graph_id}><b>{ORDINAL[index] ?? `${index + 1}.`}</b>{graph.rationale}</li>)}
      </ol>
      : single.rationale && <p className="nova-task-graph-rationale">{single.rationale}</p>}
    <div className="nova-task-graph-scroll">
      <div className="nova-task-graph-canvas" style={{ width, height }}>
        <svg width={width} height={height} aria-hidden="true">
          <defs><marker id={markerId} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto">
            <path d="M0,0 L8,4 L0,8 z" /></marker></defs>
          {laned && lanes.slice(1).map(lane => {
            const x = lane.x - LANE_GAP / 2;
            return <line key={`sep-${lane.graph.graph_id}`} className="nova-task-graph-lane-sep" x1={x} y1={PAD} x2={x} y2={height - PAD} />;
          })}
          {[...placed.values()].flatMap(({ graph, node }) => node.depends_on.map(dep => {
            const from = placed.get(key(graph, dep)), to = placed.get(key(graph, node.id));
            if (!from || !to) return null;
            const x1 = from.x + W / 2, y1 = from.y + H, x2 = to.x + W / 2, y2 = to.y;
            const mid = (y1 + y2) / 2;
            return <path key={`${graph.graph_id}-${dep}-${node.id}`} d={`M${x1},${y1} C${x1},${mid} ${x2},${mid} ${x2},${y2 - 2}`} markerEnd={`url(#${markerId})`} />;
          }))}
        </svg>
        {laned && lanes.map((lane, index) => <div key={`head-${lane.graph.graph_id}`} className="nova-task-graph-lane-head" style={{ left: lane.x, top: PAD, width: lane.width }}>
          <span>{ORDINAL[index] ?? `${index + 1}.`} 任务 {index + 1}{lane.graph.version > 1 ? ` · 第 ${lane.graph.version} 版` : ''}</span>
          <span className={`nova-task-graph-outcome is-${lane.graph.state}`}>{STATE[lane.graph.state] ?? lane.graph.state}</span>
        </div>)}
        {[...placed.entries()].map(([id, { node, x, y }]) =>
          <button key={id} type="button" className={`nova-task-graph-node is-${node.kind} status-${node.status}${node.changed ? ' is-changed' : ''}${selected === id ? ' is-selected' : ''}`}
            style={{ left: x, top: y, width: W, height: H }} aria-pressed={selected === id}
            onClick={() => setSelected(current => current === id ? null : id)}>
            <small>{STATUS[node.status] ? `${STATUS[node.status]} · ` : ''}{KIND[node.kind] ?? node.kind}{node.domain_names.length ? ` · ${node.domain_names.join('、')}` : ''}</small>
            <span>{node.goal}</span>
          </button>)}
      </div>
    </div>
    {detail && <dl className="nova-task-graph-detail">
      {laned && <><dt>所属任务</dt><dd>任务 {graphs.indexOf(detail.graph) + 1}</dd></>}
      <dt>子目标</dt><dd>{detail.node.goal}</dd>
      <dt>完成标准</dt><dd>{detail.node.done_when}</dd>
      {STATUS[detail.node.status] && <><dt>当前状态</dt><dd>{STATUS[detail.node.status]}</dd></>}
      <dt>前置步骤</dt><dd>{detail.node.depends_on.length
        ? detail.node.depends_on.map(id => detail.graph.nodes.find(node => node.id === id)?.goal ?? id).join('；') : '无，可直接开始'}</dd>
      {detailCards.length > 0 && <><dt>关联任务卡</dt>
        <dd className="nova-task-graph-actions">{detailCards.map(cardButton)}</dd></>}
    </dl>}
  </details>;
}
