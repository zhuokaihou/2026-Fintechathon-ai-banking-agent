export const stepOrder=(kind:string):string[]=>kind==='planning'
 ?['match','cash_management','stable','growth','selected','budget','allocation','details','trade']
 :['redeem','positions'].includes(kind)?['holdings','redemption_input','trade']:['match','candidates','selected','amounts','purchase_review','trade'];

// Bucket stages belong to the planning flow. Target recommendations retain a
// bucket label for display, but advance through the shared candidates stage.
export const candidateStage=(showBuckets:boolean,bucket:string|null):string=>showBuckets&&bucket?bucket:'candidates';

// View saves update the card version, while a new Agent instruction updates
// request_id. Reapply only the latter to preserve the user's live form state.
export const agentCommandKey=(taskId:string|undefined,requestId:string|undefined):string=>`${taskId??'agent'}:${requestId??'initial'}`;

/** Same-request bank refreshes cannot roll back locally completed UI steps. */
export const reconcileCompletedSteps=(local:string[],saved:string[],reset:boolean):string[]=>
 reset?[...saved]:[...local];

export const stepLabels:Record<string,string>={match:'匹配条件',cash_management:'活钱候选',stable:'稳健候选',growth:'进取候选',candidates:'产品候选',selected:'已选产品',budget:'规划资金',amounts:'申购金额',purchase_review:'申购核对',allocation:'配置建议',details:'交易明细',holdings:'勾选持仓',redemption_input:'赎回输入',trade:'本人确认与验证'};

/** 当前页：正在填写的步骤；全部完成后停留在最后一个已完成的步骤。 */
export function shownStep(order:string[],registered:string[],completed:string[]):string|undefined{
 return activeStep(order,registered,completed)??[...order].reverse().find(s=>registered.includes(s)&&completed.includes(s));
}

export type ProgressNode={stage:string;label:string;state:'done'|'current'|'todo'};
/** 顶部节点进度：只有从第一步起连续完成的步骤算已完成、可点回；第一个未完成的是当前步骤，之后的都不能跳过去。 */
export function progressNodes(order:string[],completed:string[]):ProgressNode[]{
 let open=true;
 return order.map(stage=>{
  const done=open&&completed.includes(stage);
  const state=done?'done':open?'current':'todo';
  if(!done)open=false;
  return {stage,label:stepLabels[stage]??stage,state};
 });
}

export function activeStep(order:string[],registered:string[],completed:string[]):string|undefined{
 return order.find(s=>registered.includes(s)&&!completed.includes(s));
}

