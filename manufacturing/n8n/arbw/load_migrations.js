// The deploy script embeds the reviewed migration SQL. The request body is never used.
const selection=__ARBW_MODEL_SELECTION__;
const migrations=__ARBW_MIGRATION_PAYLOAD__;
if(!selection.approved||selection.dimensions!==1024||!selection.provider||!selection.model||!selection.revision)
 throw Error('ARBW_EMBEDDING_MODEL_APPROVAL_REQUIRED');
if(!Array.isArray(migrations)||!migrations.length||migrations.some((x,i)=>x.order!==i+1||
 typeof x.id!=='string'||typeof x.sql!=='string'||!x.sql||typeof x.check_sql!=='string'))
 throw Error('ARBW_MIGRATION_RENDER_INVALID');
// The Postgres node (v2.5) passes the query through String.replace, so $ is escaped here.
return migrations.map(m=>({json:{...m,run_id:String($execution.id),
 sql_for_postgres:m.sql.split('$').join('$$'),
 check_sql_for_postgres:m.check_sql.split('$').join('$$'),
 condition_sql_for_postgres:m.condition_sql.split('$').join('$$')}}));
