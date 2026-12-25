// Check the WordPress article, turn its HTML into text chunks and prepare the
// embedding request. The body hash decides whether embedding is needed.
const r=$input.first().json;
const gate=$('Article gate').first(0).json;
const site=$('Site Loop').all(1)[0].json;
const model=__ARBW_MODEL_SELECTION__;
const fail=code=>{throw Error(code);};
if(!r||r.statusCode!==200||!r.body||typeof r.body!=='object')fail('ARBW_ARTICLE_READ_FAILED');
const p=r.body;
const stamp=v=>{
 if(typeof v!=='string'||!/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$/.test(v)||Number.isNaN(Date.parse(v+'Z')))fail('ARBW_ARTICLE_INVALID');
 return v;
};
if(String(p.id)!==gate.wp_post_id||p.type!=='post'||p.status!=='publish'||!p.title||!p.content||
 typeof p.title.rendered!=='string'||typeof p.content.rendered!=='string'||
 typeof p.link!=='string'||!/^https?:\/\/[^ /@?#]+/.test(p.link)||
 !Array.isArray(p.categories)||!Array.isArray(p.tags))fail('ARBW_ARTICLE_INVALID');
const terms=a=>a.map(v=>{if(!Number.isSafeInteger(v)||v<=0)fail('ARBW_ARTICLE_INVALID');return String(v);});
const html=p.content.rendered;
if(!html.trim())fail('ARBW_ARTICLE_BODY_EMPTY');
// Dependency-free HTML to text; script/style/noscript are not article text.
const entities={amp:'&',lt:'<',gt:'>',quot:'"',apos:"'",nbsp:' ',ndash:'–',mdash:'—'};
const text=html.replace(/<!--[\s\S]*?-->/g,'')
 .replace(/<(script|style|noscript)\b[^>]*>[\s\S]*?<\/\1\s*>/gi,'')
 .replace(/<\/?([A-Za-z][\w:-]*)(?:\s+[^<>]*?)?\s*\/?>/g,(_full,name)=>{
  if(/^(?:p|div|section|h[1-6]|li|br|hr|tr|table|figure|blockquote|pre)$/i.test(name))return '\n';
  if(/^(?:td|th)$/i.test(name))return ' ';
  return '';
 })
 .replace(/<|>/g,()=>fail('ARBW_ARTICLE_HTML_MALFORMED'))
 .replace(/&(#(?:x[0-9a-f]+|\d+)|[A-Za-z][A-Za-z0-9]*);/gi,(_m,key)=>{
  if(key[0]==='#'){const hex=key[1]?.toLowerCase()==='x';const cp=parseInt(key.slice(hex?2:1),hex?16:10);
   if(!Number.isSafeInteger(cp)||cp<1||cp>0x10ffff||(cp>=0xd800&&cp<=0xdfff))fail('ARBW_ARTICLE_ENTITY_INVALID');
   return String.fromCodePoint(cp);}
  if(!(key in entities))fail('ARBW_ARTICLE_ENTITY_UNSUPPORTED');
  return entities[key];
 })
 .replace(/\r\n?/g,'\n').replace(/[ \t]{2,}/g,' ').replace(/[ \t]*\n[ \t]*/g,'\n').replace(/\n{3,}/g,'\n\n').trim();
const points=Array.from(text);
if(!points.length)fail('ARBW_ARTICLE_TEXT_EMPTY');
const {chunk_size:size,chunk_overlap:overlap,max_chunks:maxChunks}=site.config;
const chunks=[];
for(let start=0;;){
 const end=Math.min(start+size,points.length);
 chunks.push({chunk_index:chunks.length,start_offset:start,end_offset:end,chunk_text:points.slice(start,end).join('')});
 if(chunks.length>maxChunks)fail('ARBW_ARTICLE_TOO_MANY_CHUNKS');
 if(end===points.length)break;
 start=end-overlap;
}
// SHA-256 of the UTF-8 body (Code nodes cannot load the crypto module).
function sha256(s){
 const b=unescape(encodeURIComponent(s)),K=[],H=[1779033703,3144134277,1013904242,2773480762,1359893119,2600822924,528734635,1541459225];
 for(let i=0,n=2;i<64;n++){let prime=true;for(let d=2;d*d<=n;d++)if(n%d===0){prime=false;break;}
  if(prime)K[i++]=(Math.pow(n,1/3)%1)*4294967296|0;}
 const w=[],l=b.length*8;
 for(let i=0;i<b.length;i++)w[i>>2]|=b.charCodeAt(i)<<(24-(i%4)*8);
 w[l>>5]|=0x80<<(24-l%32);w[((l+64>>9)<<4)+15]=l;
 const rot=(x,n)=>(x>>>n)|(x<<(32-n));
 for(let j=0;j<w.length;j+=16){
  const W=w.slice(j,j+16);const h=H.slice();
  for(let i=0;i<64;i++){
   if(i>=16){const a=W[i-15],c=W[i-2];
    W[i]=((W[i-16]|0)+(rot(a,7)^rot(a,18)^(a>>>3))+(W[i-7]|0)+(rot(c,17)^rot(c,19)^(c>>>10)))|0;}
   const t1=h[7]+(rot(h[4],6)^rot(h[4],11)^rot(h[4],25))+((h[4]&h[5])^(~h[4]&h[6]))+K[i]+(W[i]|0);
   const t2=(rot(h[0],2)^rot(h[0],13)^rot(h[0],22))+((h[0]&h[1])^(h[0]&h[2])^(h[1]&h[2]));
   h.unshift((t1+t2)|0);h.pop();h[4]=(h[4]+t1)|0;
  }
  for(let i=0;i<8;i++)H[i]=(H[i]+h[i])|0;
 }
 return H.map(x=>(x>>>0).toString(16).padStart(8,'0')).join('');
}
if(!model.approved||model.provider!=='voyage'||model.dimensions!==1024)fail('ARBW_EMBEDDING_MODEL_INVALID');
return [{json:{
 wp_post_id:gate.wp_post_id,known_sha:gate.known_sha,content_sha256:sha256(html),
 model:{provider:model.provider,model:model.model,revision:model.revision},
 article:{title:p.title.rendered,url:p.link,modified_gmt:stamp(p.modified_gmt),
  date_gmt:p.date_gmt===null?null:stamp(p.date_gmt),
  category_ids:terms(p.categories),tag_ids:terms(p.tags),raw_body:html,normalized_text:text},
 chunks,
 requestBody:{model:model.model,input:chunks.map(x=>x.chunk_text),input_type:'document',output_dimension:1024,truncation:false}
}}];
