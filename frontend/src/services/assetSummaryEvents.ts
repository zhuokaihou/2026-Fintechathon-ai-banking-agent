/** Shared invalidation signal; contains no bank data or authentication state. */
const listeners=new Set<(scopeChanged:boolean)=>void>();
export function invalidateAssetSummary(scopeChanged=true){for(const notify of listeners)notify(scopeChanged);}
export function subscribeAssetSummaryChanges(notify:(scopeChanged:boolean)=>void){listeners.add(notify);return()=>{listeners.delete(notify);};}
export function changesAssetFacts(method:string,url:string):boolean {
  if(!['post','put','patch','delete'].includes(method.toLowerCase()))return false;
  return /^\/wealth\/(contexts\/select|previews\/[^/]+\/execute|orders\/[^/]+\/cancel|plans\/[^/]+\/(execute|progress)|tasks\/[^/]+\/progress)(?:\?|$)/.test(url);
}
