-- Reconcile only active requests tied to this exact route, request and PEV.
create or replace function private.reconcile_finished_route_requests(p_route_id bigint)
returns void
language sql
set search_path = ''
as $$
  update public.scheduling_requests q
     set status = outcome.result
    from (
      select s.route_id, s.request_id, s.pev_id,
             case when bool_and(s.status = 'completed') then 'completed'
                  when bool_and(s.status in ('failed','skipped')) then 'not_completed' end as result
        from public.route_stops s
        join public.routes r on r.id=s.route_id and r.status='finished'
       where s.route_id=p_route_id and s.request_id is not null
       group by s.route_id, s.request_id, s.pev_id
    ) outcome
   where q.id=outcome.request_id and q.route_id=outcome.route_id and q.pev_id=outcome.pev_id
     and q.status in ('scheduled','in_service') and outcome.result is not null;
$$;
revoke all on function private.reconcile_finished_route_requests(bigint) from public, anon, authenticated;

create or replace function private.sync_requests_after_route_finish()
returns trigger language plpgsql security definer set search_path = '' as $$
begin
  perform private.reconcile_finished_route_requests(new.id);
  return new;
end;
$$;
revoke all on function private.sync_requests_after_route_finish() from public, anon, authenticated;

drop trigger if exists routes_sync_finished_requests on public.routes;
create trigger routes_sync_finished_requests after update of status on public.routes
for each row when (new.status='finished' and old.status is distinct from new.status)
execute function private.sync_requests_after_route_finish();

-- Recover existing requests without touching open routes or terminal requests.
select private.reconcile_finished_route_requests(candidate.route_id)
from (select distinct q.route_id from public.scheduling_requests q
      join public.routes r on r.id=q.route_id
      where r.status='finished' and q.status in ('scheduled','in_service')) candidate;
