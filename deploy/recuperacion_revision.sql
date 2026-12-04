-- Candidato para probar en una base aislada antes de generar la migración.
begin;

create table safara.correos_seguridad (
  usuario_id uuid primary key references safara.usuarios(id) on delete cascade,
  email text not null,
  verificado_en timestamptz not null default now()
);

create table safara.enlaces_seguridad (
  usuario_id uuid not null references safara.usuarios(id) on delete cascade,
  finalidad text not null check (finalidad in ('verificar', 'recuperar')),
  email text not null,
  token_hash text not null unique check (token_hash ~ '^[0-9a-f]{64}$'),
  caduca_en timestamptz not null,
  primary key (usuario_id, finalidad)
);

alter table safara.correos_seguridad enable row level security;
alter table safara.enlaces_seguridad enable row level security;
revoke all on safara.correos_seguridad, safara.enlaces_seguridad
  from public, anon, authenticated, service_role;

commit;
