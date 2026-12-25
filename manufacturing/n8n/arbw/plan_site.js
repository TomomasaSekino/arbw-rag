// Compare the site's complete public list with the known articles.
// An incomplete list never hides or updates anything.
const site=$('Site Loop').all(1)[0].json;
let known=$('Start site run').first(0).json.known;
if(typeof known==='string')known=JSON.parse(known);
const pages=$input.all().map(x=>x.json);
let complete=true,diagnostic_code=null,posts=[];
try{
 if(!pages.length)throw Error('missing');
 let total=null,pageCount=null;const seen=new Set();
 for(let i=0;i<pages.length;i++){
  const r=pages[i],h=r.headers||{};
  const header=k=>h[k]??h[k.toLowerCase()]??h[k.toUpperCase()];
  const expectedRaw=header('x-wp-total'),pagesRaw=header('x-wp-totalpages');
  if(!/^(?:0|[1-9][0-9]*)$/.test(String(expectedRaw))||!/^(?:0|[1-9][0-9]*)$/.test(String(pagesRaw)))throw Error('headers');
  const expected=Number(expectedRaw),p=Number(pagesRaw),count=Math.max(1,p);
  if(p===0&&expected!==0)throw Error('page');
  if(r.statusCode!==200||!Array.isArray(r.body)||(total!==null&&(total!==expected||pageCount!==count))||
   r.body.length>100||(i<count-1&&r.body.length!==100))throw Error('page');
  total=expected;pageCount=count;
  for(const x of r.body){
   if(!x||!Number.isSafeInteger(x.id)||x.id<1||seen.has(x.id)||typeof x.modified_gmt!=='string'||
    !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$/.test(x.modified_gmt)||Number.isNaN(Date.parse(x.modified_gmt+'Z')))throw Error('row');
   seen.add(x.id);posts.push({id:String(x.id),modified_gmt:x.modified_gmt});
  }
 }
 if(pages.length!==pageCount||posts.length!==total)throw Error('total');
 if(!Array.isArray(known))throw Error('known');
}catch(e){
 const reasons={missing:'MISSING_PAGE',headers:'HEADERS_INVALID',page:'PAGE_INVALID',row:'ROW_INVALID',total:'TOTAL_MISMATCH',known:'KNOWN_INVALID'};
 complete=false;posts=[];diagnostic_code='ARBW_INVENTORY_'+(reasons[e?.message]||'INCOMPLETE');
}
const old=new Map((complete?known:[]).map(x=>[x.wp_post_id,x]));
let candidates=[];
for(const p of posts){
 const k=old.get(p.id);old.delete(p.id);
 if(!k||k.suppressed||!k.content_sha256||k.modified_gmt!==p.modified_gmt)
  candidates.push({wp_post_id:p.id,known_sha:k?.content_sha256||null});
}
const missing=[...old.values()].filter(x=>!x.suppressed).map(x=>x.wp_post_id);
candidates.sort((a,b)=>BigInt(a.wp_post_id)<BigInt(b.wp_post_id)?-1:1);
// The candidate limit is shared by all sites of this run; earlier sites use it first.
const iteration=$('Site Loop').context.currentRunIndex;
if(!Number.isSafeInteger(iteration)||iteration<0)throw Error('ARBW_SITE_ITERATION_INVALID');
let used=0;
for(let i=0;i<iteration;i++)used+=$('Summarize site').all(0,i)[0].json.target_count;
const remaining=Math.max(0,site.config.candidate_limit-used);
const backlog=Math.max(0,candidates.length-remaining);
candidates=candidates.slice(0,remaining);
const common={execution_id:site.execution_id,complete,diagnostic_code,missing,backlog,target_count:candidates.length};
if(!candidates.length)return [{json:{...common,wp_post_id:null,known_sha:null}}];
return candidates.map(c=>({json:{...common,...c}}));
