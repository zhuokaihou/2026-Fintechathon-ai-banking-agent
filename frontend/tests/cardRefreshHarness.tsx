import React,{useState} from 'react';
import {createRoot} from 'react-dom/client';
import NovaCalendarMutationCard from '../src/components/NovaCalendarMutationCard';
import NovaCollectionCard from '../src/components/NovaCollectionCard';
import NovaCardOperationCard from '../src/components/NovaCardOperationCard';
import {apiClient} from '../src/services/api';
const base={
 calendar:{entry_id:'calendar',action:'add',status:'PENDING',card:{version:1,
  fields:{action:'add',title:'原日程',start_date:'2026-10-29',start_time:'10:00'},options:{targets:[]},missing_fields:[]}},
 collection:{collection_id:'collection',status:'DRAFT',selected_payer_user_ids:[],unknown_names:[],
  card:{version:1,fields:{},options:{payers:[{option_id:'U2',name:'测试联系人',label:'测试联系人',selected:false}],receive_accounts:[]}}},
 card:{entry_id:'card',action:'card_batch_update',card_id:'CARD1',
  bank_card:{card_id:'CARD1',card_type:'DEBIT',status:'ACTIVE',card_number:'0000',single_txn_limit_fen:10000,daily_txn_limit_fen:20000,single_txn_cap_fen:100000,daily_txn_cap_fen:100000},
  card:{card_id:'card',card_type:'card_operation',version:1,status:'DRAFT',editable:true,cancellable:true,
   fields:{card_id:'CARD1',tab:'card_set_transaction_limits',single_txn_limit:'100',daily_txn_limit:'200'},
   options:{tabs:[{option_id:'card_set_transaction_limits',label:'调整限额',available:true,selected:true}],status_actions:[]},
   missing_fields:[],pending_changes:[],blocking:null,operation:null}},
};
function selectPayer(collection:typeof base.collection, selected:boolean){
 return {...collection,selected_payer_user_ids:selected?['U2']:[],card:{...collection.card,version:collection.card.version+1,
  options:{...collection.card.options,payers:collection.card.options.payers.map(payer=>({...payer,selected}))}}};
}
let collectionSnapshot=base.collection;
apiClient.defaults.adapter=async config=>{
 if(config.url==='/nova/task-sessions/isolated/cards/collection/collection/changes'){
  const {changes}=JSON.parse(config.data);
  collectionSnapshot=selectPayer(collectionSnapshot,changes.select?.includes('U2')??false);
  return {config,status:200,statusText:'OK',headers:{},data:{collection_cards:[collectionSnapshot]}};
 }
 throw new Error('Bank requests forbidden in isolated refresh test');
};
function Harness(){
 const [data,setData]=useState<any>(base);
 return <><button onClick={()=>setData(structuredClone(data))}>模拟无关刷新</button>
  <button onClick={()=>{
    collectionSnapshot=selectPayer(data.collection,true);
    setData({
      calendar:{...data.calendar,card:{...data.calendar.card,version:data.calendar.card.version+1,
        fields:{...data.calendar.card.fields,title:'模型修改日程',start_time:'11:30'}}},
      card:{...data.card,card:{...data.card.card,version:data.card.card.version+1,
        fields:{...data.card.card.fields,single_txn_limit:'150',daily_txn_limit:'220'}}},
      collection:collectionSnapshot,
    });
  }}>模拟真实字段更新</button>
  <NovaCalendarMutationCard task={data.calendar} sessionId="isolated" disabled={false} onUpdated={()=>{}}/>
  <NovaCollectionCard card={data.collection} session={{session_id:'isolated'} as any} disabled={false}
    onUpdated={result=>setData((previous:any)=>({...previous,collection:result.collection_cards[0]}))}/>
  <NovaCardOperationCard task={data.card} sessionId="isolated" disabled={false} onUpdated={()=>{}}/>
 </>;
}
createRoot(document.getElementById('root')!).render(<Harness/>);
