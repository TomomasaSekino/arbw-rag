// Search request check (CT-11, IF-04). The Webhook's Header Auth is the only gate.
// Settings are embedded by the deploy script.
const SEARCH_CONFIG=__ARBW_SEARCH_CONFIG__;
const MODEL_SELECTION=__ARBW_MODEL_SELECTION__;
const item=$input.first().json;
const h=item.headers||{};
const uuid=()=>'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,c=>{const r=Math.floor(Math.random()*16);return (c==='x'?r:(r&3|8)).toString(16);});
const supplied=h['x-request-id']||h['X-Request-ID'];
const request_id=typeof supplied==='string'&&/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(supplied)?supplied:uuid();
const contentType=String(h['content-type']||h['Content-Type']||'').split(';')[0].trim().toLowerCase();
let body=item.body,malformed=false;
if(typeof body==='string'){try{body=JSON.parse(body);}catch{body=null;malformed=true;}}
const has=k=>Object.prototype.hasOwnProperty.call(body,k);
let error_id=null,http_status=400,limit=SEARCH_CONFIG.limit;
if(contentType!=='application/json'){error_id='IERR-03';http_status=415;}
else if(malformed||!body||typeof body!=='object'||Array.isArray(body)||has('filters')||has('vector')||typeof body.query!=='string'||!body.query.trim())error_id='IERR-03';
else if(has('limit')&&(!Number.isInteger(body.limit)||body.limit<1))error_id='IERR-03';
else if(has('limit'))limit=Math.min(body.limit,SEARCH_CONFIG.limit);
if(!MODEL_SELECTION.approved||MODEL_SELECTION.dimensions!==1024){error_id='IERR-07';http_status=503;}
return [{json:{ok:!error_id,error_id,http_status,request_id,query:error_id?null:body.query.trim(),limit,
 model:MODEL_SELECTION.model,provider:MODEL_SELECTION.provider,revision:MODEL_SELECTION.revision}}];
