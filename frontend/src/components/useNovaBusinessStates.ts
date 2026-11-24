import {useEffect, type Dispatch, type MutableRefObject, type SetStateAction} from 'react';
import {apiClient} from '../services/api';
import {
  flushNovaWealthView, getNovaBillActions, getNovaTaskSession,
  type NovaBillAction, type NovaBillResult, type NovaExecutionQueue,
  type NovaReply, type NovaTaskGraph, type NovaTaskRequest, type NovaTaskSession, type NovaWealthCard,
} from '../services/nova';
import type {TaskMeta} from './NovaTaskPresentation';

export type NovaCompletedTurn = {reply:NovaReply;sessionId:string;requestId:string};
export type NovaFailedTurn = {sessionId:string;requestId:string};
type TurnInput = {turn:NovaCompletedTurn|null;failure:NovaFailedTurn|null;sessionRef:MutableRefObject<string|null>};

export function businessRequestContext(sessionVersion:number|undefined):Partial<NovaTaskRequest> {
  return {session_version:sessionVersion||0};
}

export async function prepareNovaBusinessTurn(request:NovaTaskRequest,
  flushPresentation:(sessionId:string)=>Promise<unknown>):Promise<void> {
  await flushNovaWealthView();
  if (request.session_id) await flushPresentation(request.session_id);
}

export function useNovaBillState({turn,failure,sessionRef}:TurnInput, actions:{
  mergeResults:(items:NovaBillResult[])=>void;
  mergeGraphs:(items:NovaTaskGraph[])=>void;
  refreshGraphs:()=>void;
  hasGraphs:boolean;
  setActions:Dispatch<SetStateAction<NovaBillAction[]>>;
  setError:Dispatch<SetStateAction<string>>;
}) {
  useEffect(() => {
    if (!turn || sessionRef.current !== turn.sessionId) return;
    const {reply,sessionId} = turn;
    if (reply.bill_result_cards) actions.mergeResults(reply.bill_result_cards);
    if (reply.task_graphs?.length) actions.mergeGraphs(reply.task_graphs);
    else if (actions.hasGraphs) actions.refreshGraphs();
    if (reply.tool_calls.some(call => call.name === 'manage_task_card' && callDomain(call) === 'bill')) {
      void getNovaBillActions(sessionId).then(items => {
        if (sessionRef.current === sessionId) actions.setActions(items);
      }).catch(() => actions.setError('账单确认卡读取失败，请重新打开对话核对。'));
    }
  }, [turn]);
  useEffect(() => {
    const sessionId=turnInputFailureSession(failure,sessionRef);
    if (!sessionId) return;
    void getNovaBillActions(sessionId).then(items => {
      if (sessionRef.current === sessionId) actions.setActions(items);
    }).catch(() => {});
  }, [failure]);
}

function turnInputFailureSession(failure:NovaFailedTurn|null,sessionRef:MutableRefObject<string|null>):string|null {
  return failure && sessionRef.current === failure.sessionId ? failure.sessionId : null;
}

export function useNovaTaskState({turn,failure,sessionRef}:TurnInput, actions:{
  setSession:Dispatch<SetStateAction<NovaTaskSession|null>>;
  setError:Dispatch<SetStateAction<string>>;
}) {
  useEffect(() => {
    if (!turn || sessionRef.current !== turn.sessionId) return;
    const {reply,sessionId} = turn;
    if (reply.session_version !== undefined && (reply.transfer_tasks || reply.collection_cards)) {
      actions.setSession(previous => ({ session_id: sessionId, session_version: reply.session_version!,
        transfer_tasks: reply.transfer_tasks || [], collection_cards: reply.collection_cards || [],
        card_operations: previous?.session_id === sessionId ? previous?.card_operations : undefined,
        payment_request_tasks: reply.payment_request_tasks || (previous?.session_id === sessionId ? previous?.payment_request_tasks : undefined),
        subscription_tasks: previous?.session_id === sessionId ? previous?.subscription_tasks : undefined,
        calendar_tasks: previous?.session_id === sessionId ? previous?.calendar_tasks : undefined,
        shop_tasks: previous?.session_id === sessionId ? previous?.shop_tasks : undefined,
        scheduled_tasks: previous?.session_id === sessionId ? previous?.scheduled_tasks : undefined,
        contact_tasks: previous?.session_id === sessionId ? previous?.contact_tasks : undefined,
      }));
    }
    if (reply.execution_queue?.steps.some(step => step.review_operation_id) ||
      reply.tool_calls.some(call => call.name === 'manage_task_card' && !call.result.error)) {
      void getNovaTaskSession(sessionId).then(fresh => {
        if (sessionRef.current === sessionId) actions.setSession(fresh);
      }).catch(() => actions.setError('任务卡读取失败，请重新打开对话。'));
    }
  }, [turn]);
  useEffect(() => {
    const sessionId=turnInputFailureSession(failure,sessionRef);
    if (!sessionId) return;
    void getNovaTaskSession(sessionId).then(fresh => {
      if (sessionRef.current === sessionId) actions.setSession(fresh);
    }).catch(() => {});
  }, [failure]);
}

export function useNovaWealthState({turn,sessionRef}:TurnInput, actions:{
  setCards:Dispatch<SetStateAction<NovaWealthCard[]>>;
}) {
  useEffect(() => {
    if (!turn || sessionRef.current !== turn.sessionId) return;
    if (turn.reply.wealth_cards) actions.setCards(turn.reply.wealth_cards);
  }, [turn]);
}

export function useNovaQueueState({turn,sessionRef}:TurnInput,
  setQueue:Dispatch<SetStateAction<NovaExecutionQueue|null>>) {
  useEffect(() => {
    if (!turn || sessionRef.current !== turn.sessionId) return;
    if (turn.reply.execution_queue !== undefined) setQueue(turn.reply.execution_queue);
  }, [turn]);
}

type ToolCall = NovaCompletedTurn['reply']['tool_calls'][number];
/** 统一任务卡工具按返回卡片的 card_type 归入卡片展示所属的业务。 */
const callDomain = (call: ToolCall): string | undefined => {
  if (call.name !== 'manage_task_card') return undefined;
  const type = (call.result.card as { card_type?: string } | null | undefined)?.card_type;
  if (type === 'card_operation' || type === 'card_virtual' || type === 'card_select') return 'card';
  return type?.startsWith('wealth_') ? 'wealth' : type;
};

export function useNovaPresentationState({turn,sessionRef}:TurnInput,
  setPlacements:Dispatch<SetStateAction<Record<string,string>>>) {
  useEffect(() => {
    if (!turn || sessionRef.current !== turn.sessionId) return;
    const {reply,sessionId,requestId} = turn;
    if (!reply.tool_calls.some(call => callDomain(call) && !call.result.error)) return;
    void apiClient.get<(TaskMeta&{type:string;request_id?:string})[]>(`/nova/presentation/${sessionId}`).then(({data}) => {
      if (sessionRef.current !== sessionId) return;
      const changed=data.filter(item=>!item.finished&&!item.released&&reply.tool_calls.some(call=>!call.result.error&&callDomain(call)===item.type));
      setPlacements(old=>({...old,...Object.fromEntries(changed.map(item=>[item.key,requestId]))}));
      for (const item of changed) void apiClient.post(`/nova/presentation/${sessionId}/position`,{key:item.key,request_id:requestId,existing:true}).catch(()=>{});
    });
  }, [turn]);
}
