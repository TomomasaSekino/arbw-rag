// Decide whether to fetch the next article: skip the empty marker, and defer
// inside an ASFNPS posting window (JST 07:20-07:35 / 12:20-12:35 / 19:20-19:35),
// when the article's time budget would run into the next window, or past the
// manual run limit.
const c=$input.first().json;
const site=$('Site Loop').all(1)[0].json;
const config=site.config;
if(c.wp_post_id===null)
 return [{json:{wp_post_id:null,fetch:false,outcome_code:c.complete?'EMPTY':'ERROR',error:c.diagnostic_code}}];
const now=Date.now();
const JST=9*3600*1000,DAY=24*3600*1000;
const WINDOW_MS=15*60000;
const dayStart=Math.floor((now+JST)/DAY)*DAY-JST;
let deadline=Infinity,inWindow=false;
for(const t of config.asfnps_blackout_starts_jst){
 const [h,m]=t.split(':').map(Number);
 let start=dayStart+(h*60+m)*60000;
 if(start<=now&&now<start+WINDOW_MS)inWindow=true;
 if(start<=now)start+=DAY;
 deadline=Math.min(deadline,start);
}
if(site.trigger_type==='manual')deadline=Math.min(deadline,site.started_ms+config.manual_max_run_ms);
if(inWindow||now+config.article_time_budget_ms>deadline)
 return [{json:{wp_post_id:c.wp_post_id,fetch:false,outcome_code:'DEFERRED'}}];
return [{json:{wp_post_id:c.wp_post_id,known_sha:c.known_sha,fetch:true,
 url:site.baseUrl+'/wp-json/wp/v2/posts/'+encodeURIComponent(c.wp_post_id)}}];
