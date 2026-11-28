import { useState } from 'react';
import { createRoot } from 'react-dom/client';
import NovaTaskGraph from '../src/components/NovaTaskGraph';
import { NovaPresentationProvider, NovaTaskSlot, useNovaPresentation } from '../src/components/NovaTaskPresentation';
import type { NovaTaskGraph as Graph } from '../src/services/nova';

const session = 'graph-links';
const initial: Graph = {
  graph_id: 'test-graph', request_id: 'test-request', version: 1, rationale: '先核对订阅账单，再保存日程',
  state: 'waiting_user', outcome: 'waiting_user', complex: false,
  nodes: [
    { id: '1', goal: '核对订阅账单', kind: 'query', domains: ['subscription'], domain_names: ['订阅'],
      done_when: '取得订阅明细', depends_on: [], level: 0, status: 'done' },
    { id: '2', goal: '保存日程', kind: 'prepare', domains: ['calendar'], domain_names: ['日程'],
      done_when: '本人确认日程', depends_on: ['1'], level: 1, status: 'waiting_user',
      task_ids: ['linked', 'missing'] },
  ],
};

function CalendarForm({ onConfirm }: { onConfirm: () => void }) {
  return <form onSubmit={event => {
    event.preventDefault();
    onConfirm();
  }}>
    <button type="submit">本人确认保存日程</button>
  </form>;
}

function Fixture() {
  const presentation = useNovaPresentation();
  const [graph, setGraph] = useState(initial);
  return <>
    <NovaTaskGraph graphs={[graph]} linkedCards={ids => presentation.linkedCards(session, ids)}
      onRevealCard={key => presentation.revealCard(session, key)} />
    <NovaTaskSlot meta={{ key: 'calendar:linked', session, label: '核对订阅日程', destination: 'calendar',
      ready: true, finished: graph.state === 'completed' }}>
      <CalendarForm onConfirm={() => setGraph({ ...graph, state: 'completed', outcome: 'completed',
        nodes: graph.nodes.map(node => ({ ...node, status: 'done' })) })} />
    </NovaTaskSlot>
    <NovaTaskSlot meta={{ key: 'transfer:linked', session: 'other-session', label: '另一会话的转账',
      destination: 'transfer', ready: true }}>
      <div>其他任务表单</div>
    </NovaTaskSlot>
  </>;
}

createRoot(document.getElementById('root')!).render(<NovaPresentationProvider><Fixture /></NovaPresentationProvider>);
