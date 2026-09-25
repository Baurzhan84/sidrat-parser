-- Закрываем snapshot-таблицу от anon/authenticated. Скрипты ходят под postgres (BYPASSRLS) — не затронуты.
alter table public.tenders_economics_snapshot_20260727 enable row level security;
