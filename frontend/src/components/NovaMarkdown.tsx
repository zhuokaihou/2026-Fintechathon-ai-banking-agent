import Markdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { NovaMarkdownTable } from './NovaResultTable';
import type { ReactNode } from 'react';

const TableWithVerifiedTransactions = ({ children }: { children?: ReactNode }) => <NovaMarkdownTable hasVerifiedTransactions>{children}</NovaMarkdownTable>;

/** 模型回答以 Markdown 呈现；原始 HTML 不参与渲染。 */
export default function NovaMarkdown({ content,onConversation,onStartPlanning,disabled=false,hasVerifiedTransactions=false }: {
  content: string;onConversation?:(sessionId:string)=>void;onStartPlanning?:()=>void;disabled?:boolean;hasVerifiedTransactions?:boolean;
}) {
  return <div className="nova-markdown">
    <Markdown remarkPlugins={[remarkGfm]} skipHtml components={{
      table: hasVerifiedTransactions ? TableWithVerifiedTransactions : NovaMarkdownTable,
      a: ({ children, href }) => href==='#nova-start-wealth-planning'&&onStartPlanning
        ?<button type="button" className="secondary" disabled={disabled} onClick={onStartPlanning}>一键进入理财规划</button>
        :href?.match(/^#nova-conversation=(NOVA-[A-Za-z0-9-]+)$/)&&onConversation
        ?<button type="button" className="secondary" onClick={()=>onConversation(href.slice('#nova-conversation='.length))}>{children}</button>
        :<a href={href} target="_blank" rel="noopener noreferrer">{children}</a>,
      img: ({ alt }) => <span>{alt || '图片'}</span>,
    }}>{content}</Markdown>
  </div>;
}
