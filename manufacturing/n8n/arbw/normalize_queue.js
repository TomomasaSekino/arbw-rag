const rows=$input.all().map(x=>x.json).filter(x=>Object.keys(x).length);
const out=[];
for(const r of rows){const v={};for(const [k,x] of Object.entries(r))v[k.split('\n')[0].trim()]=x;
 if(String(v.STATUS||'').trim()==='完了'&&String(v.WP_POST_ID||'').trim())out.push({site_id:String(v.SITE_ID||'').trim(),wp_post_id:String(v.WP_POST_ID).trim(),keyword:String(v.KEYWORD||'').trim(),row_number:r.row_number??null});
}
if(!rows.length||!out.length)throw Error('A02_QUEUE_EMPTY');
return [{json:{rows:out}}];
