import {useEffect,useState} from 'react';
import * as w from '../../services/wealth';
import TableWorkbench from './TableWorkbench';
import {scopeKey} from './tableData';
export default function LiveTablePanel({userId,revision,onActivity,active}:{userId:string;revision:number;onActivity:()=>void;active:boolean}){
  const [facts,setFacts]=useState<{owner:string;assets:w.Assets;tasks:w.WealthTask[]}|null>(null);const [error,setError]=useState('');const [reload,setReload]=useState(0);
  useEffect(()=>{if(!active)return;let live=true;setError('');
    void Promise.all([w.get<w.Assets>('/assets'),w.get<{items:w.WealthTask[]}>('/tasks')]).then(([assets,tasks])=>{if(live)setFacts({owner:userId,assets,tasks:tasks.items});}).catch((error:unknown)=>{if(live)setError((error as {response?:{status?:number}})?.response?.status===401?'登录已过期，请退出并重新登录；暂不可操作。':'持仓暂时无法读取，请刷新后重试。');});
    return()=>{live=false;};
  },[active,userId,revision,reload]);
  return <section aria-label="登录账户双表">
    <button className="secondary" onClick={()=>setReload(n=>n+1)}>刷新登录账户记录</button>{error&&<p role="alert">{error}</p>}
    {facts?.owner===userId?<TableWorkbench assets={facts.assets} scopeKey={scopeKey(facts.assets,userId)} refreshKey={reload+revision} onActivity={()=>{setReload(n=>n+1);onActivity();}}
      blockedAccounts={error?facts.assets.cash.map(a=>a.account_id):facts.tasks.filter(t=>!['COMPLETED','PARTIAL_COMPLETED','CANCELLED','FAILED'].includes(t.status)&&(t.control_mode!=='AGENT'||t.status==='PAUSED')).map(t=>t.account_id)}/>:!error&&<p>正在读取本人持仓…</p>}
  </section>;
}
