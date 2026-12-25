// Count one site's results. A failed start reaches here directly.
const site=$('Site Loop').all(1)[0].json;
const base={execution_id:site.execution_id,siteId:site.siteId,account_id:null,missing:[],
 target_count:0,updated_count:0,error_count:1,skipped_count:0,success_count:0,result_code:'FAILURE'};
if($prevNode.name==='Start site run')return [{json:base}];
const plan=$('Plan site').first(0).json;
const rows=$input.all().map(x=>x.json);
const n=code=>rows.filter(x=>x.outcome_code===code).length;
const error=n('ERROR')+(rows.length===Math.max(1,plan.target_count)?0:1);
const deferred=n('DEFERRED');
return [{json:{...base,account_id:$('Start site run').first(0).json.account_id,
 missing:plan.complete?plan.missing:[],target_count:plan.target_count,
 updated_count:n('UPDATED'),error_count:error,skipped_count:deferred,
 success_count:n('UPDATED')+n('UNCHANGED'),
 result_code:error?'FAILURE':(deferred||plan.backlog)?'PARTIAL_FAILURE':'SUCCESS'}}];
