// A03 article list / A04 article body request, from a Webhook or from a
// sub-workflow call ({operation:'article_list'} or {operation:'article_body',site_id,wp_post_id}).
const fromList=$('Article list Webhook').isExecuted,fromBody=$('Article body Webhook').isExecuted;
let operation,contentType,body;
if(fromList||fromBody){
 const item=$input.first().json;
 operation=fromList?'article_list':'article_body';
 contentType=String(item.headers?.['content-type']||'').split(';')[0].trim().toLowerCase();
 body=item.body;
 if(typeof body==='string'){try{body=JSON.parse(body);}catch{body=null;}}
}else{
 const items=$input.all();
 const input=items.length===1?items[0].json:null;
 operation=input?.operation;
 contentType='application/json';
 if(input&&typeof input==='object'){const {operation:_op,...rest}=input;body=rest;}else body=null;
}
const reject=(status,code)=>[{json:{ok:false,operation:'none',site_id:'',wp_post_id:'0',status,response:{error:{code}}}}];
if(contentType!=='application/json')return reject(415,'UNSUPPORTED_MEDIA_TYPE');
if(body===null||typeof body!=='object'||Array.isArray(body))return reject(400,'INVALID_REQUEST');
if(operation==='article_list'){
 if(Object.keys(body).length!==0)return reject(400,'INVALID_REQUEST');
 return [{json:{ok:true,operation,site_id:'',wp_post_id:'0'}}];
}
if(operation!=='article_body')return reject(400,'INVALID_REQUEST');
const id=body.wp_post_id;
const textId=typeof id==='number'&&Number.isSafeInteger(id)?String(id):typeof id==='string'?id:'';
if(Object.keys(body).sort().join(',')!=='site_id,wp_post_id'||typeof body.site_id!=='string'||!body.site_id.trim()||
 body.site_id.length>253||!/^[1-9][0-9]{0,18}$/.test(textId)||BigInt(textId)>9223372036854775807n)
 return reject(400,'INVALID_REQUEST');
return [{json:{ok:true,operation,site_id:body.site_id,wp_post_id:textId}}];
