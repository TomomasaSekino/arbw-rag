// Build the search response (CT-13, CT-14). Never return scores, internal ids,
// exception messages, the query or vectors.
const req=$('Validate search').first(0).json;
const row=$input.first()?.json||{};
const fail=(code,status)=>[{json:{status,response:{request_id:req.request_id,error:{code}}}}];
if(!req.ok)return fail(req.error_id,req.error_id==='IERR-03'?(req.http_status===415?415:400):503);
if($prevNode.name==='Query embedding')return fail('IERR-07',503);
if(row.error!==undefined){
 const timeout=/timeout|57014/i.test(String(row.error?.message??row.error));
 return fail(timeout?'IERR-05':'IERR-04',timeout?503:500);
}
if(row.ready!==true)return fail('IERR-07',503);
const items=Array.isArray(row.results)?row.results:null;
if(!items||items.length>req.limit||items.length>5)return fail('IERR-04',500);
const results=items.map((x,i)=>({rank:i+1,article_id:String(x.article_id),chunk_index:Number(x.chunk_index),
 content:String(x.text),title:String(x.title),url:String(x.url),wp_modified_at:String(x.wp_modified_at),
 categories:Array.isArray(x.categories)?x.categories.map(Number):[],tags:Array.isArray(x.tags)?x.tags.map(Number):[]}));
if(results.some(x=>!Number.isInteger(x.chunk_index)||x.chunk_index<0||
 x.categories.some(v=>!Number.isInteger(v)||v<0)||x.tags.some(v=>!Number.isInteger(v)||v<0)))return fail('IERR-04',500);
return [{json:{status:200,response:{request_id:req.request_id,result_count:results.length,results}}}];
