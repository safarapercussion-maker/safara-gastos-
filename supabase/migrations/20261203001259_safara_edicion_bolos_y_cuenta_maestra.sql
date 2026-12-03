alter table safara.actuaciones
  add column enlace_maps text not null default '' check (char_length(enlace_maps) <= 2048),
  add column cambios_aviso text not null default '';

create table safara.control_administracion (
  unico boolean primary key default true check (unico),
  usuario_id uuid not null references safara.usuarios(id) on delete restrict
);
alter table safara.control_administracion enable row level security;
revoke all on safara.control_administracion from public, anon, authenticated, service_role;
