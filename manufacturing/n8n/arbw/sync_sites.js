// Sites, run ids and settings for one sync. Add a site only here.
const SITES=[
 {siteId:'site-a.example',baseUrl:'https://site-a.example'},
 {siteId:'site-b.example',baseUrl:'https://site-b.example'}
];
const config=__ARBW_SYNC_CONFIG__;
const trigger_type=$('Daily 01:00 JST').isExecuted?'scheduled':'manual';
const started_ms=Date.now();
const uuid=()=>'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g,k=>{
 const n=Math.floor(Math.random()*16);return(k==='x'?n:(n&3)|8).toString(16);
});
const seen=new Set();
return SITES.map(s=>{
 if(seen.has(s.siteId)||!/^[a-z0-9.-]+$/.test(s.siteId)||!/^https:\/\/[a-z0-9.-]+$/.test(s.baseUrl))
  throw Error('ARBW_SITE_CONFIG_INVALID');
 seen.add(s.siteId);
 return {json:{...s,execution_id:uuid(),trigger_type,started_ms,config}};
});
