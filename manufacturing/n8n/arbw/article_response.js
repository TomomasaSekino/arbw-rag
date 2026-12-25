// Response for the article list (A03) and article body (A04).
const req=$('Article request').first(0).json;
const row=$input.first()?.json||{};
if(!req.ok)return [{json:{status:req.status,response:req.response}}];
const internal=[{json:{status:500,response:{error:{code:'INTERNAL_ERROR'}}}}];
if(row.error!==undefined||$input.all().length!==1)return internal;
if(req.operation==='article_list'){
 if(!Array.isArray(row.articles))return internal;
 return [{json:{status:200,response:{result_count:row.articles.length,results:row.articles}}}];
}
if(row.title==null)return [{json:{status:404,response:{error:{code:'ARTICLE_NOT_FOUND'}}}}];
if(typeof row.body!=='string'||typeof row.content_sha256!=='string')return internal;
return [{json:{status:200,response:{title:row.title,url:row.url,wp_modified_at:row.wp_modified_at,
 body:row.body,content_sha256:row.content_sha256}}}];
