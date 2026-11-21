import {useCallback,useEffect,useRef,useState} from 'react';
import {streamNovaSpeech} from '../services/voice';

function speechSegments(markdown:string):string[]{
  const plain=markdown.replace(/\[([^\]]+)\]\([^)]+\)/g,'$1')
    .replace(/\*\*|__|`/g,'').replace(/\s+/g,' ').trim();
  const segments:string[]=[];
  for(let start=0;start<plain.length;){
    let end=Math.min(start+500,plain.length);
    if(end<plain.length){
      const boundary=Math.max(plain.lastIndexOf('。',end),plain.lastIndexOf('！',end),plain.lastIndexOf('？',end),plain.lastIndexOf('；',end));
      if(boundary>start+150)end=boundary+1;
    }
    const part=plain.slice(start,end).trim();
    if(part)segments.push(part);
    start=end;
  }
  return segments;
}

function pcmFromChunk(encoded:string):Uint8Array{
  const binary=atob(encoded);
  const bytes=Uint8Array.from(binary,character=>character.charCodeAt(0));
  if(bytes.length<12||String.fromCharCode(...bytes.subarray(0,4))!=='RIFF')return bytes;
  if(String.fromCharCode(...bytes.subarray(8,12))!=='WAVE')throw new Error('朗读音频格式无效。');
  const view=new DataView(bytes.buffer,bytes.byteOffset,bytes.byteLength);
  for(let offset=12;offset+8<=bytes.length;){
    const name=String.fromCharCode(...bytes.subarray(offset,offset+4));
    const size=view.getUint32(offset+4,true);
    if(name==='data')return bytes.subarray(offset+8);
    offset+=8+size+(size%2);
  }
  throw new Error('朗读音频格式无效。');
}

export function useNovaSpeech(scope:string){
  const [active,setActive]=useState<string|null>(null);
  const [error,setError]=useState<{id:string;message:string}|null>(null);
  const controller=useRef<AbortController|null>(null);
  const audioContext=useRef<AudioContext|null>(null);
  const sources=useRef<Set<AudioBufferSourceNode>>(new Set());
  const activeRef=useRef<string|null>(null);

  // 停止朗读只停掉音源、保留 AudioContext 复用：每次按麦克风都重建音频通道
  // 会让部分耳机重新切换音频模式，拖慢录音开始。通道只在切换会话或卸载时关闭。
  const stop=useCallback(()=>{
    controller.current?.abort();controller.current=null;
    for(const source of sources.current){try{source.stop();}catch{}}
    sources.current.clear();
    activeRef.current=null;setActive(null);
  },[]);
  useEffect(()=>()=>{
    stop();
    if(audioContext.current){void audioContext.current.close().catch(()=>{});audioContext.current=null;}
  },[scope,stop]);

  const prepare=()=>{
    if(typeof AudioContext==='undefined')return;
    try{
      if(!audioContext.current||audioContext.current.state==='closed')audioContext.current=new AudioContext();
      void audioContext.current.resume().catch(()=>{});
    }catch{}
  };

  const play=async(id:string,markdown:string)=>{
    if(activeRef.current!==null)stop();
    setError(null);
    const segments=speechSegments(markdown);
    if(!segments.length)return;
    const pending=new AbortController();controller.current=pending;
    activeRef.current=id;setActive(id);
    try{
      if(typeof AudioContext==='undefined')throw new Error('当前浏览器不支持实时朗读。');
      const reusable=audioContext.current&&audioContext.current.state!=='closed'?audioContext.current:null;
      const context=reusable??new AudioContext();audioContext.current=context;
      await context.resume();
      for(const segment of segments){
        let nextStart=context.currentTime+0.05;
        let lastEnded:Promise<void>|null=null;
        let carry:number|null=null;
        await streamNovaSpeech(segment,pending.signal,encoded=>{
          if(pending.signal.aborted)return;
          let bytes=pcmFromChunk(encoded);
          if(carry!==null){const joined=new Uint8Array(bytes.length+1);joined[0]=carry;joined.set(bytes,1);bytes=joined;carry=null;}
          if(bytes.length%2){carry=bytes[bytes.length-1];bytes=bytes.subarray(0,-1);}
          if(!bytes.length)return;
          const samples=bytes.length/2;
          const buffer=context.createBuffer(1,samples,24000);
          const channel=buffer.getChannelData(0);
          for(let i=0;i<samples;i++){
            let value=bytes[i*2]|(bytes[i*2+1]<<8);
            if(value>=32768)value-=65536;
            channel[i]=value/32768;
          }
          const source=context.createBufferSource();source.buffer=buffer;
          source.connect(context.destination);
          const startsAt=Math.max(context.currentTime+0.02,nextStart);
          nextStart=startsAt+buffer.duration;
          sources.current.add(source);
          lastEnded=new Promise<void>(resolve=>{
            source.onended=()=>{sources.current.delete(source);resolve();};
          });
          source.start(startsAt);
        });
        if(pending.signal.aborted)return;
        if(carry!==null)throw new Error('朗读音频格式无效。');
        if(!lastEnded)throw new Error('朗读未返回音频，请重试。');
        await lastEnded;
      }
    }catch(failure){
      if(!pending.signal.aborted){
        const message=failure instanceof Error&&failure.message.startsWith('朗读')?failure.message:'朗读失败，请稍后重试。';
        setError({id,message});
      }
    }finally{
      if(controller.current===pending)stop();
    }
  };
  const toggle=(id:string,markdown:string)=>activeRef.current===id?stop():play(id,markdown);
  return {active,error,play,toggle,prepare,stop};
}
