const b=$input.first().json.body;
if(!b||typeof b!=='object'||Array.isArray(b))throw Error('A02_BAD_REQUEST');
const op=b.op;
if(!['queue','count','generate','insert'].includes(op))throw Error('A02_BAD_OPERATION');
if(['count','generate'].includes(op)&&(typeof b.prompt!=='string'||!b.prompt.length||b.prompt.length>120000))throw Error('A02_BAD_PROMPT');
if(op==='insert'){
 const p=b.payload;
 if(!p||typeof p!=='object'||!['site-a.example','site-b.example'].includes(p.site_id)||typeof p.wp_post_id!=='string'||! /^[1-9][0-9]{0,18}$/.test(p.wp_post_id)||BigInt(p.wp_post_id)>9223372036854775807n||typeof p.keyword!=='string'||!p.keyword.trim()||p.keyword.length>500||!['shaman_queue','kw_file_llm','llm'].includes(p.source)||!p.evidence||typeof p.evidence!=='object'||Array.isArray(p.evidence))throw Error('A02_BAD_INSERT');
 if(p.source!=='shaman_queue'&&(!p.content_sha256||! /^[0-9a-f]{64}$/.test(p.content_sha256)))throw Error('A02_BAD_HASH');
}
return [{json:{op,prompt:b.prompt,payload:b.payload}}];
