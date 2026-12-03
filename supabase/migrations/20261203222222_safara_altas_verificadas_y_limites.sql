create table safara.solicitudes_alta (
  id uuid primary key default gen_random_uuid(),
  email text not null unique check (email=lower(btrim(email))),
  nombre text not null,
  token_hash text unique check (token_hash is null or char_length(token_hash)=64),
  caduca_en timestamptz,
  creado_en timestamptz not null default now(),
  correo_verificado_en timestamptz,
  aprobado_en timestamptz,
  aprobado_por uuid references safara.usuarios(id) on delete set null,
  activado_en timestamptz,
  check (aprobado_en is null or correo_verificado_en is not null),
  check (activado_en is null or aprobado_en is not null)
);
create index solicitudes_alta_pendientes on safara.solicitudes_alta (correo_verificado_en, id)
  where correo_verificado_en is not null and aprobado_en is null;
create table safara.limites_operativos (
  ambito text not null,
  clave text not null,
  tramo timestamptz not null,
  intentos integer not null check (intentos > 0),
  primary key (ambito, clave, tramo)
);
create index limites_operativos_tramo on safara.limites_operativos(tramo);
alter table safara.solicitudes_alta enable row level security;
alter table safara.limites_operativos enable row level security;
revoke all on safara.solicitudes_alta, safara.limites_operativos from public, anon, authenticated, service_role;
