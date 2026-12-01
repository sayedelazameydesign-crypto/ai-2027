-- CELIA (#206): per-change server-side memory op closing the runner/instant race.
--
-- Previously RelayMemoryBackend.save re-read celia_memory and called
-- celia_memory_replace(full_snapshot); an instant write landing in the HTTP
-- round-trip between re-read and replace was deleted by replace's
-- `delete where id not in (...)`.
--
-- celia_memory_apply(p_insert jsonb, p_delete integer[], p_expect_absent integer[])
-- executes atomically in one Postgres transaction without ever touching
-- unmentioned ids:
--   1. p_expect_absent: raises SQLSTATE 23505 (HTTP 409 via PostgREST) if any
--      listed id already exists in celia_memory;
--   2. p_delete: deletes ONLY the listed ids (`where id = any(...)`);
--   3. p_insert: inserts ONLY the given rows with `on conflict (id) do nothing`,
--      raising SQLSTATE 23505 (rolling back the entire transaction, including
--      any deletes) if inserted_count <> expected_count or duplicate ids were
--      supplied in p_insert;
--   4. enforces <= 1000 total rows in celia_memory.
-- celia_memory_replace remains solely for the one-shot Sheet -> Supabase import
-- when celia_memory is empty.

create or replace function public.celia_memory_apply(
  p_insert jsonb default '[]'::jsonb,
  p_delete integer[] default '{}'::integer[],
  p_expect_absent integer[] default '{}'::integer[]
)
returns integer
language plpgsql
security definer
set search_path = public
as $$
declare
  ins jsonb := coalesce(p_insert, '[]'::jsonb);
  del_ids integer[] := coalesce(p_delete, '{}'::integer[]);
  abs_ids integer[] := coalesce(p_expect_absent, '{}'::integer[]);
  want integer;
  distinct_ids integer;
  inserted integer;
  n integer;
begin
  if jsonb_typeof(ins) is distinct from 'array' or jsonb_array_length(ins) > 1000 then
    raise exception 'celia_memory_apply: p_insert must be an array of at most 1000 items';
  end if;
  if cardinality(del_ids) > 1000 or cardinality(abs_ids) > 1000 then
    raise exception 'celia_memory_apply: id arrays must have at most 1000 items';
  end if;
  if exists (select 1 from jsonb_array_elements(ins) r where r->>'id' is null) then
    raise exception 'celia_memory_apply: every inserted row needs an id';
  end if;

  if cardinality(abs_ids) > 0 and exists (
    select 1 from public.celia_memory where id = any(abs_ids)
  ) then
    raise exception 'celia_memory_conflict: expected-absent id already exists'
      using errcode = '23505';
  end if;

  if cardinality(del_ids) > 0 then
    delete from public.celia_memory where id = any(del_ids);
  end if;

  want := jsonb_array_length(ins);
  if want > 0 then
    select count(distinct (r->>'id')::integer) into distinct_ids
    from jsonb_array_elements(ins) r;
    if distinct_ids <> want then
      raise exception 'celia_memory_conflict: duplicate ids in p_insert'
        using errcode = '23505';
    end if;

    insert into public.celia_memory (id, kind, text, source, created_at, confidence)
    select (r->>'id')::integer, r->>'kind', r->>'text', r->>'source',
           coalesce((r->>'created_at')::timestamptz, now()),
           coalesce((r->>'confidence')::real, 1)
    from jsonb_array_elements(ins) r
    on conflict (id) do nothing;

    get diagnostics inserted = row_count;
    if inserted <> want then
      raise exception 'celia_memory_conflict: id already exists'
        using errcode = '23505';
    end if;
  end if;

  select count(*) into n from public.celia_memory;
  if n > 1000 then
    raise exception 'celia_memory_apply: memory exceeds 1000 items';
  end if;
  return n;
end;
$$;

revoke all on function public.celia_memory_apply(jsonb, integer[], integer[])
  from public, anon, authenticated;
grant execute on function public.celia_memory_apply(jsonb, integer[], integer[])
  to service_role;
