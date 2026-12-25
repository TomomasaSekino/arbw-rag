INSERT INTO arbw.event_log (execution_id,article_id,component_code,function_id,event_code,result_code,stage,safe_detail)
VALUES ($1::uuid,NULL,'CMP-06','STAT-03','sync_deferred_deadline','DEFERRED','SYNC','{}'::jsonb)
RETURNING event_id::text AS event_id, result_code;