import {createContext,useContext,useEffect,useRef} from 'react';
import type {ReactNode} from 'react';

export interface StepContext {
 taskId:string;instruction?:{id:string;action:string;stage:string|null};
 draft?:(data:Record<string,unknown>)=>void;
 completed:string[];active?:string;shown?:string;register:(stage:string)=>()=>void;complete:(...stages:string[])=>void;
 backtrack:(stage:string)=>void;
 invalidate?:(...stages:string[])=>void;
 reopenedStage?:string;
}

export function useStepReady(stage:string,ready:boolean){
 const context=useContext(WealthStepContext);
 useEffect(()=>{if(ready)context?.complete(stage);},[ready,stage,context?.complete]);
}
export const WealthStepContext=createContext<StepContext|null>(null);

/** 选品相关的步骤页；不属于任何步骤卡的选品说明和结果只在这些页上显示。 */
export const PICKING_STAGES=['match','candidates','cash_management','stable','growth','selected','budget'];

/** 当前显示的步骤页是否在 stages 中；不在聊天任务卡里（没有步骤上下文）时总是显示。 */
export function useStepVisible(stages:string[]):boolean{
 const context=useContext(WealthStepContext);
 if(!context)return true;
 const shown=context.shown??context.active;
 return !!shown&&stages.includes(shown);
}

export function useStepInstruction(stage:string,handler:(action:string)=>void|Promise<void>){
 const context=useContext(WealthStepContext);const consumed=useRef<string>();const callback=useRef(handler);callback.current=handler;
 useEffect(()=>{const command=context?.instruction;
  if(!command||command.stage!==stage||consumed.current===command.id)return;
  consumed.current=command.id;void callback.current(command.action);
 },[context?.instruction?.id,context?.instruction?.stage,stage]);
}

/** 一次只显示一个步骤页；步骤间的前进与回退由卡片顶部的节点进度条承担。 */
export default function AgentStepCard({stage,title,children,onAdvance,canContinue=false}:{stage:string;title:string;children:ReactNode;onAdvance?:(action:string)=>void|Promise<void>;canContinue?:boolean}){
 const context=useContext(WealthStepContext);
 useEffect(()=>context?.register(stage),[stage,context?.register]);
 useStepInstruction(stage,action=>{if(context?.active!==stage)return;if(action==='next_batch'&&onAdvance)return onAdvance(action);if(canContinue)context?.complete(stage);});
 if(!context)return <>{children}</>;
 const done=context.completed.includes(stage),visible=(context.shown??context.active)===stage;
 return <section hidden={!visible} data-wealth-active={!done&&visible?'true':undefined} className={`wealth-step-card ${done?'is-completed':''}`} aria-label={title}>
  <header><strong>{title}{done?' · 已完成':''}</strong></header>
  <div className="wealth-step-body"><fieldset disabled={done||!visible}>{children}</fieldset></div>
  {!done&&canContinue&&<button type="button" onClick={()=>context.complete(stage)}>继续</button>}
 </section>;
}
