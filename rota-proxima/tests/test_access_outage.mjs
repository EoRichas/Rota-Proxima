import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import * as mod from 'node:module';

// Execute the actual Edge handler without network calls or Supabase credentials.
const source=readFileSync(new URL('../supabase/functions/rota-admin/index.ts',import.meta.url),'utf8');
const edgeTest=mod.stripTypeScriptTypes ? test : test.skip;
function edge({enabled=false,count=null,error=null,loginFailure='',authError=null,session=null}={}) {
  let handler, writes=0;
  const Deno={
    env:{get:key=>key==='ROTA_ALLOW_INITIAL_SETUP' && enabled ? 'true' : undefined},
    serve:fn=>{handler=fn;}
  };
  const client={
    from:table=>({
      select:(_,options)=>options?.head ? {count,error} : {
        eq(){return this;},gte(){return this;},order(){return this;},
        limit:()=>({data:[],error:loginFailure==='attempts' ? {} : null}),
        ilike(){return this;},
        maybeSingle:()=>({data:loginFailure ? null : {id:'1',active:true},error:loginFailure==='profile' ? {} : null})
      },
      update:()=>({eq:()=>({})}),
      insert(){writes++;}
    }),
    auth:{admin:{createUser(){writes++;throw Error('unexpected creation');}},
      signInWithPassword:()=>({data:{session},error:authError})}
  };
  const code=mod.stripTypeScriptTypes(source.replace(/^import .*$/m,''));
  Function('Deno','createClient',code)(Deno,()=>client);
  return {writes:()=>writes,call:action=>handler({method:'POST',headers:new Headers(),
    json:async()=>({action,username:'sample',password:'test-only',name:'Example'})})};
}

edgeTest('setup defaults to closed, even on an empty database',async()=>{
  const e=edge({count:0});
  assert.equal((await (await e.call('setup-status')).json()).needs_setup,false);
  assert.equal((await e.call('setup')).status,403);
  assert.equal(e.writes(),0);
});
edgeTest('a missing count or query error cannot authorize setup',async()=>{
  for(const options of [{count:null},{count:0,error:{status:526}},{count:-1}]){
    const e=edge({enabled:true,...options});
    for(const action of ['setup-status','setup'])assert.equal((await e.call(action)).status,503);
    assert.equal(e.writes(),0);
  }
});
edgeTest('opt-in requires a successful exact zero',async()=>{
  for(const count of [0,8]){
    const e=edge({enabled:true,count});
    assert.equal((await (await e.call('setup-status')).json()).needs_setup,count===0);
    if(count)assert.equal((await e.call('setup')).status,409);
  }
});
edgeTest('provider failures do not count as incorrect passwords',async()=>{
  for(const options of [{loginFailure:'attempts'},{loginFailure:'profile'},{authError:{status:526}},{authError:{status:0}}]){
    const e=edge(options);
    assert.equal((await e.call('login')).status,503);
    assert.equal(e.writes(),0);
  }
  const e=edge({authError:{status:400,code:'invalid_credentials'}});
  assert.equal((await e.call('login')).status,401);
  assert.equal(e.writes(),1);
});

edgeTest('valid credentials still return the authenticated session',async()=>{
  const e=edge({session:{access_token:'sample',refresh_token:'refresh'}});
  const response=await e.call('login');
  assert.equal(response.status,200);
  assert.equal((await response.json()).user.id,'1');
});
