import {apiClient} from './api';

export interface VoiceStatus {ready:boolean;message:string;max_seconds:number;max_bytes:number}
export const getVoiceStatus = async (signal?:AbortSignal):Promise<VoiceStatus> =>
  (await apiClient.get('/nova/voice/status',{signal})).data;
export const transcribeVoice = async (audio:Blob,signal:AbortSignal,partial=false):Promise<string> => {
  const result=await apiClient.post('/nova/voice/transcriptions',audio,{
    headers:{'Content-Type':audio.type||'audio/webm'},signal,
    params:partial?{partial:true}:undefined,timeout:partial?9000:85000,
  });
  return result.data.text;
};

export const synthesizeNovaSpeech = async (text:string,signal:AbortSignal):Promise<Blob> => {
  const result=await apiClient.post('/nova/voice/speech',{text},{signal,responseType:'blob',timeout:50000});
  return result.data as Blob;
};

export async function streamNovaSpeech(text:string,signal:AbortSignal,onAudio:(pcmBase64:string)=>void):Promise<void>{
  const token=localStorage.getItem('token');
  const response=await fetch('/api/v1/nova/voice/speech/stream',{
    method:'POST',signal,headers:{'Content-Type':'application/json',Accept:'text/event-stream',
      ...(token?{Authorization:`Bearer ${token}`}:{})},body:JSON.stringify({text}),
  });
  if(!response.ok){
    const body=await response.json().catch(()=>({})) as {detail?:{message?:string}};
    throw new Error(body.detail?.message||'朗读服务暂不可用，请稍后重试。');
  }
  if(!response.body)throw new Error('浏览器无法读取朗读音频流。');
  const reader=response.body.getReader(),decoder=new TextDecoder();
  let buffer='',done=false;
  try{
    for(;;){
      const part=await reader.read();
      buffer+=decoder.decode(part.value,{stream:!part.done});
      let boundary:number;
      while((boundary=buffer.indexOf('\n\n'))>=0){
        const block=buffer.slice(0,boundary);buffer=buffer.slice(boundary+2);
        const data=block.split('\n').filter(line=>line.startsWith('data:')).map(line=>line.slice(5).trim()).join('\n');
        if(!data)continue;
        const event=JSON.parse(data) as {type:string;data?:string;message?:string};
        if(event.type==='audio'&&event.data)onAudio(event.data);
        if(event.type==='error')throw new Error(event.message||'朗读生成失败，请重试。');
        if(event.type==='done'){done=true;return;}
      }
      if(part.done)break;
    }
    if(!done)throw new Error('朗读生成中断，请重试。');
  }finally{reader.releaseLock();}
}
