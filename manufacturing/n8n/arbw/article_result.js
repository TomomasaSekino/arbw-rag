// One result per article, whether it was saved, skipped or failed.
// Only fixed ARBW_* codes are kept from errors; messages are not copied.
const x=$input.first().json||{};
const c=$('Article Loop').all(1)[0].json;
const ok=['UPDATED','UNCHANGED','EMPTY','DEFERRED'];
if(ok.includes(x.outcome_code))return [{json:{wp_post_id:c.wp_post_id,outcome_code:x.outcome_code}}];
const message=String(x.error?.message??x.error??'');
const code=(message.match(/ARBW_[A-Z0-9_]+/)||['ARBW_ARTICLE_FAILED'])[0];
return [{json:{wp_post_id:c.wp_post_id,outcome_code:'ERROR',error:code}}];
