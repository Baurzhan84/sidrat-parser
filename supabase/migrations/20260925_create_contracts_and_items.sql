-- Реестр договоров goszakup (товары). Существующие таблицы не трогаем.
-- Применено к проекту alpjuoyketnhtsjaqccw 2026-09-25 через Supabase MCP (create_contracts_and_items).
create table if not exists public.contracts (
    id               bigint primary key,          -- ID договора на портале (/egzcontract/cpublic/show/{id})
    reg_number       text,                         -- номер в реестре договоров
    contract_number  text,
    announce_number  text,                         -- номер закупки/объявления
    contract_type    text,
    status           text,
    portal_created_at timestamp,
    sign_date        date,                         -- дата заключения
    customer_name    text,
    customer_bin     text,
    customer_kato    text,                         -- КАТО района, по которому договор найден в реестре
    region           text,
    supplier_name    text,
    supplier_bin     text,
    supplier_vat     text,
    method_plan      text,
    method_fact      text,
    subject_type     text,
    fin_year         int,
    plan_sum         numeric,                      -- общая плановая сумма
    result_sum       numeric,                      -- сумма по итогам закупки
    final_sum        numeric,                      -- общая итоговая сумма
    fact_sum         numeric,
    list_sum         numeric,                      -- сумма из списка реестра
    discount_pct     numeric generated always as (
        case when plan_sum > 0 and final_sum > 0
             then round((plan_sum - final_sum) / plan_sum * 100, 2) end) stored,
    fetch_state      text not null default 'listed',   -- listed | done | error
    fetch_attempts   int  not null default 0,
    fetch_error      text,
    listed_at        timestamptz not null default now(),
    fetched_at       timestamptz
);
create index if not exists contracts_fetch_state_idx on public.contracts (fetch_state);
create index if not exists contracts_sign_date_idx   on public.contracts (sign_date);
create index if not exists contracts_region_idx      on public.contracts (region);

create table if not exists public.contract_items (
    id            bigint primary key,              -- «Ид» позиции договора
    contract_id   bigint not null references public.contracts(id) on delete cascade,
    plan_point_id bigint,                          -- «П/П», пункт плана
    ktru          text,                            -- код КТРУ, напр. 204132.590.000032
    ktru_group    text generated always as (split_part(ktru, '.', 1)) stored,
    name          text,
    quantity      numeric,
    unit          text,
    unit_price    numeric,                         -- цена за единицу по договору (у плательщиков НДС — с НДС)
    amount        numeric
);
create index if not exists contract_items_contract_idx on public.contract_items (contract_id);
create index if not exists contract_items_ktru_idx     on public.contract_items (ktru);
create index if not exists contract_items_group_idx    on public.contract_items (ktru_group);

-- Прогресс обхода списка реестра: одно окно = (КАТО района, период)
create table if not exists public.contract_crawl_windows (
    kato        text not null,
    date_from   date not null,
    date_to     date not null,
    total       int,
    pages_done  int  not null default 0,
    done        boolean not null default false,
    updated_at  timestamptz not null default now(),
    primary key (kato, date_from, date_to)
);

-- Доступ только серверным скриптам (роль postgres обходит RLS); наружу через API не отдаём.
alter table public.contracts              enable row level security;
alter table public.contract_items         enable row level security;
alter table public.contract_crawl_windows enable row level security;
