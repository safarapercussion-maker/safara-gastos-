set local lock_timeout = '2s';
alter table safara.solicitudes_alta
  add column if not exists nombre_clave text,
  add column if not exists perfil_pendiente jsonb;
create unique index if not exists solicitudes_alta_directas_nombre_unico
  on safara.solicitudes_alta (nombre_clave)
  where perfil_pendiente is not null;
