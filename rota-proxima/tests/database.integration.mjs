import assert from 'node:assert/strict';
import fs from 'node:fs';
import test from 'node:test';
import {PGlite} from '@electric-sql/pglite';
const fixture=fs.readFileSync(new URL('./fixtures/migration_base.sql',import.meta.url),'utf8');
const upgrade=fs.readFileSync(new URL('../supabase/migrations/20261016183641_route_precision_drum_inventory_and_durable_evidence_sync.sql',import.meta.url),'utf8');
const uuid=n=>`00000000-0000-0000-0000-${String(n).padStart(12,'0')}`;
async function database(){const db=new PGlite();await db.exec(fixture);await db.exec(upgrade);return db;}
async function actor(db,n,role='authenticated'){
 await db.query("select set_config('request.jwt.claim.sub',$1,false),set_config('request.jwt.claims',$2,false)",[n?uuid(n):'',JSON.stringify({role})]);
 await db.exec(`set role ${role}`);
}
const payload=JSON.stringify([{id:3,sequence:2,planned_distance_m:4,planned_duration_s:5},{id:2,sequence:3,planned_distance_m:6,planned_duration_s:7}]);
test('migração preserva tambor de PEV atendido e deixa novo como Entrega',async()=>{
 const db=await database();try{const {rows}=await db.query('select id,drum_installed from pevs order by id');assert.deepEqual(rows,[{id:1,drum_installed:false},{id:2,drum_installed:true}]);}finally{await db.close();}
});
test('motorista reordena apenas pendentes; conclusão e histórico ficam preservados',async()=>{
 const db=await database();try{await actor(db,2);await db.query('select public.reorder_pending_stops(1,$1::bigint[],$2::jsonb)',[[2,3],payload]);await db.exec('reset role');const {rows}=await db.query('select id,sequence,status from route_stops order by sequence');assert.deepEqual(rows,[{id:1,sequence:1,status:'completed'},{id:3,sequence:2,status:'pending'},{id:2,sequence:3,status:'pending'}]);assert.equal((await db.query("select count(*)::int as n from audit_logs where action='manual_reorder'")).rows[0].n,1);}finally{await db.close();}
});
test('outro motorista e Qualidade não conseguem reordenar',async()=>{
 const db=await database();try{for(const n of [3,4]){await actor(db,n);await assert.rejects(db.query('select public.reorder_pending_stops(1,$1::bigint[],$2::jsonb)',[[2,3],payload]));await db.exec('reset role');}}finally{await db.close();}
});
test('ordem repetida ou desatualizada é recusada sem alterar a rota',async()=>{
 const db=await database();try{await actor(db,2);await assert.rejects(db.query('select public.reorder_pending_stops(1,$1::bigint[],$2::jsonb)',[[3,2],payload]),/mudou/);await assert.rejects(db.query('select public.reorder_pending_stops(1,$1::bigint[],$2::jsonb)',[[2,3],JSON.stringify([{id:2,sequence:2},{id:2,sequence:3}])]),/inválidas/);}finally{await db.close();}
});
test('fila só permite ao autor reservar a evidência e não a reserva duas vezes',async()=>{
 const db=await database();try{await actor(db,3);assert.equal((await db.query('select * from public.claim_evidence_sync()')).rows.length,0);await db.exec('reset role');await actor(db,2);assert.equal((await db.query('select * from public.claim_evidence_sync()')).rows.length,1);assert.equal((await db.query('select * from public.claim_evidence_sync()')).rows.length,0);await db.query("select public.fail_evidence_sync(1,'rede indisponível')");await db.exec('reset role');const e=(await db.query('select sharepoint_status,next_retry_at>now() as backoff from route_evidences')).rows[0];assert.equal(e.sharepoint_status,'error');assert.equal(e.backoff,true);}finally{await db.close();}
});
test('service_role retoma reserva abandonada; autor desativado perde acesso',async()=>{
 const db=await database();try{await db.exec("update route_evidences set sharepoint_status='syncing',sharepoint_started_at=now()-interval '11 minutes'");await actor(db,null,'service_role');assert.equal((await db.query('select * from public.claim_evidence_sync()')).rows.length,1);await db.exec('reset role');await db.exec(`update profiles set active=false where id='${uuid(2)}'`);await actor(db,2);await assert.rejects(db.query('select * from public.claim_evidence_sync()'),/permissão/);}finally{await db.close();}
});
test('somente Admin pode liberar erros esgotados para nova tentativa',async()=>{
 const db=await database();try{await db.exec("update route_evidences set sharepoint_status='error',sharepoint_attempts=8,next_retry_at=now()+interval '1 day'");await actor(db,2);await assert.rejects(db.query('select public.reset_failed_evidence_sync()'),/permissão/);await db.exec('reset role');await actor(db,1);await db.query('select public.reset_failed_evidence_sync()');assert.equal((await db.query('select * from public.claim_evidence_sync()')).rows.length,1);}finally{await db.close();}
});
test('confirmação de sincronização aceita serviço e nega outro motorista',async()=>{
 const db=await database();try{await actor(db,3);await assert.rejects(db.query("select public.update_own_evidence_sync(1,'synced')"),/permissão/);await db.exec('reset role');await actor(db,null,'service_role');await db.query("select public.update_own_evidence_sync(1,'synced','remote-id')");await db.exec('reset role');assert.equal((await db.query('select sharepoint_status from route_evidences')).rows[0].sharepoint_status,'synced');}finally{await db.close();}
});

test('endereço exigido apenas na Meta; duas solicitações mantêm paradas e históricos distintos',async()=>{
 const db=await database();
 try{
  await db.exec(`alter table pevs add active boolean default true, add deleted_at timestamptz;
    insert into pevs(id,name) values (88,'Meta Reciclagem'),(89,'Meta Reciclagem Filial');
    create table scheduling_requests(id bigint primary key,pev_id bigint references pevs);
    alter table route_evidences add stop_id bigint, add evidence_type text;
    create function private.current_app_role() returns text language sql as $$select public.current_app_role()$$;
    alter table route_stops add service_type text default 'collection', add request_id bigint references scheduling_requests on delete set null;
    insert into scheduling_requests values (1,88);`);
  await db.exec(fs.readFileSync(new URL('../supabase/migrations/20261119171426_meta_pickup_address.sql',import.meta.url),'utf8'));
  await db.exec("update pevs set name='Meta (renomeada)' where id=88");
  await assert.rejects(db.exec("insert into scheduling_requests(id,pev_id) values(2,88)"),/CEP/);
  await db.exec("insert into scheduling_requests(id,pev_id) values(2,89)");
  const a={cep:'18000-000',street:'Rua A',number:'10',lat:-23,lng:-47};
  await assert.rejects(db.query('update scheduling_requests set pickup_address=$1 where id=2',[a]),/cadastro/);
  for(const [id,address] of [[3,a],[4,{...a,street:'Rua B',number:'20'}]]){
   await db.query('insert into scheduling_requests values ($1,88,$2)',[id,address]);
   await db.query('insert into route_stops(id,pev_id,request_id) values ($1,88,$2)',[100+id,id]);
  }
  await assert.rejects(db.exec('insert into route_stops(id,pev_id,request_id) values (110,89,3)'));
  await assert.rejects(db.exec("insert into route_stops(id,pev_id) values(200,88)"),/solicitação/);
  await assert.rejects(db.exec("insert into route_stops(id,pev_id,request_id,service_type) values(200,88,3,'delivery')"),/somente coleta/);
  await assert.rejects(db.exec("update route_stops set service_type='delivery' where id=103"),/somente coleta/);
  await assert.rejects(db.exec("update pevs set drum_installed=true where id=88"));
  await db.exec("create trigger check_driver_photos before update of status on route_stops for each row execute function private.require_driver_stop_photos()");
  await actor(db,2);
  await assert.rejects(db.exec("update route_stops set status='completed' where id=103"),/foto do local/);
  await db.exec("insert into route_evidences(id,stop_id,evidence_type) values(8,103,'stop_location'),(9,2,'stop_location')");
  await db.exec("update route_stops set status='completed' where id=103");
  await assert.rejects(db.exec("update route_stops set status='completed' where id=2"),/foto do tambor/);
  await db.exec('reset role');
  assert.equal((await db.query('select drum_installed from pevs where id=88')).rows[0].drum_installed,false);
  await db.exec('delete from scheduling_requests where id=3');
  assert.deepEqual((await db.query("select pickup_address->>'street' as street from route_stops where id in (103,104) order by id")).rows,[{street:'Rua A'},{street:'Rua B'}]);
 }finally{await db.close();}
});

test('finalização concilia as solicitações pela parada, inclusive nas rotas antigas', async () => {
  const db=await database();
  try {
    await db.exec(`alter table route_stops add request_id bigint;
      create table scheduling_requests(id bigint primary key,route_id bigint,pev_id bigint,status text);
      insert into routes(id,status) values(10,'finished'),(11,'in_progress'),(12,'in_progress');
      insert into scheduling_requests values (10,10,1,'scheduled'),(11,11,1,'in_service'),(12,11,1,'scheduled'),
        (13,12,1,'scheduled'),(14,11,1,'cancelled'),(15,11,1,'scheduled'),(16,11,1,'scheduled');
      insert into route_stops(id,route_id,pev_id,status,sequence,request_id) values
        (10,10,1,'completed',1,10),(11,11,1,'completed',1,11),(12,11,1,'failed',2,12),
        (13,11,1,'completed',3,13),(14,11,1,'completed',4,14),(15,11,2,'completed',5,15),(16,11,1,'pending',6,16);`);
    await db.exec(fs.readFileSync(new URL('../supabase/migrations/20261201172000_sync_requests_on_route_finish.sql',import.meta.url),'utf8'));
    const statuses=async()=>(await db.query('select status from scheduling_requests order by id')).rows.map(r=>r.status);
    assert.deepEqual(await statuses(),['completed','in_service','scheduled','scheduled','cancelled','scheduled','scheduled']);
    await db.exec("update routes set status='finished' where id=11");
    assert.deepEqual(await statuses(),['completed','completed','not_completed','scheduled','cancelled','scheduled','scheduled']);
  } finally {await db.close();}
});
