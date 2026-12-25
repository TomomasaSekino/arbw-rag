// Report which migrations were applied or skipped, and the ACTIVE model.
const loaded=$('Load reviewed migrations').all(0).map(i=>i.json);
const records=loaded.map((m,i)=>{
 const rows=$('Check migration applied').all(0,i).map(x=>x.json);
 if(rows.length!==1||typeof rows[0].applied!=='boolean')throw Error('ARBW_MIGRATION_RESULT_INCOMPLETE');
 return {migration_id:m.id,result:rows[0].applied?'skipped':'applied'};
});
const condition=$input.first().json;
if(!condition||condition.lifecycle_state!=='ACTIVE'||condition.dimensions!==1024)
 throw Error('ARBW_EMBEDDING_CONDITION_INVALID');
return [{json:{applied:records.filter(x=>x.result==='applied').map(x=>x.migration_id),
 skipped:records.filter(x=>x.result==='skipped').map(x=>x.migration_id),
 model:condition.model_id,execution_id:loaded[0].run_id}}];
