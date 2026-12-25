// Return one summary for the whole sync after every site has finished.
const sites=$('Sync sites').all(0).map(x=>x.json);
const reports=sites.map((s,i)=>{
 const r=$('Summarize site').all(0,i)[0]?.json,f=$('Finish site run').all(0,i)[0]?.json;
 if(!r||!f||r.siteId!==s.siteId||f.execution_id!==r.execution_id||f.result_code!==r.result_code)
  throw Error('ARBW_SYNC_FINALIZATION_INVALID');
 return r;
});
const sum=k=>reports.reduce((n,r)=>n+r[k],0);
return [{json:{processed_count:sum('target_count'),success_count:sum('success_count'),
 failure_count:sum('error_count'),execution_id:reports.map(r=>r.execution_id)}}];
