-- SAFARA: ampliación aditiva de actuaciones, ensayos, contratos y avisos.
alter table safara.actuaciones add column if not exists contrato_estado text not null default 'PENDIENTE'
  check (contrato_estado in ('PENDIENTE','FIRMADO'));
alter table safara.actuaciones add column if not exists contrato_firmado_en timestamptz;
alter table safara.actuaciones add column if not exists contrato_firmado_por uuid references safara.usuarios(id) on delete set null;
alter table safara.actuaciones add column if not exists contrato_aviso_habilitado boolean not null default false;
alter table safara.actuaciones add column if not exists duracion_minutos integer check (duracion_minutos between 1 and 1440);
alter table safara.actuaciones add column if not exists punto_encuentro text not null default '';
alter table safara.actuaciones add column if not exists recordatorio_minutos integer check (recordatorio_minutos between 0 and 10080);
create table if not exists safara.bajas_actuacion (
  actuacion_id bigint not null references safara.actuaciones(id) on delete restrict,
  usuario_id uuid not null references safara.usuarios(id) on delete restrict,
  motivo text not null check (length(btrim(motivo)) between 1 and 500),
  administrador_id uuid references safara.usuarios(id) on delete set null,
  realizada_en timestamptz not null default now(),
  primary key (actuacion_id,usuario_id)
);
create table if not exists safara.contratos_historial (
  id bigint generated always as identity primary key,
  actuacion_id bigint not null references safara.actuaciones(id) on delete restrict,
  anterior text not null check (anterior in ('PENDIENTE','FIRMADO')),
  nuevo text not null check (nuevo in ('PENDIENTE','FIRMADO')),
  administrador_id uuid references safara.usuarios(id) on delete set null,
  realizado_en timestamptz not null default now()
);
create table if not exists safara.contratos_documentos (
  actuacion_id bigint primary key references safara.actuaciones(id) on delete restrict,
  fichero text not null, contenido bytea not null check (octet_length(contenido) between 5 and 5242880),
  guardado_por uuid references safara.usuarios(id) on delete set null,
  guardado_en timestamptz not null default now()
);
create table if not exists safara.ensayos_extraordinarios (
  id bigint generated always as identity primary key,
  titulo text not null, fecha date not null, hora time, lugar text not null default '',
  apertura timestamptz, cierre timestamptz, aviso text not null default '',
  publicar boolean not null default false, avisar boolean not null default false,
  creado_por uuid references safara.usuarios(id) on delete set null,
  actualizado_en timestamptz not null default now(),
  check (not publicar or (hora is not null and length(btrim(lugar))>0 and apertura is not null and cierre is not null and apertura<cierre)),
  unique(fecha,titulo)
);
create table if not exists safara.avisos_operativos (
  grupo text not null, version integer not null check (version>=0),
  tipo text not null check(tipo in ('semanal','extraordinario','calendario','contrato')),
  usuario_id uuid references safara.usuarios(id) on delete set null,
  destinatario text not null, datos jsonb not null, firma text not null,
  estado text not null default 'PENDIENTE' check(estado in ('PENDIENTE','ENVIANDO','ERROR','ENVIADO','OBSOLETO')),
  intento uuid, reserva_hasta timestamptz, vence_en timestamptz,
  proximo_intento timestamptz not null default now(), intentos integer not null default 0,
  creado_en timestamptz not null default now(), enviado_en timestamptz,
  primary key(grupo,version)
);
create index if not exists avisos_operativos_pendientes_idx on safara.avisos_operativos (proximo_intento,creado_en) where estado in ('PENDIENTE','ERROR','ENVIANDO');
create index if not exists bajas_actuacion_usuario_idx on safara.bajas_actuacion(usuario_id);
create index if not exists contratos_historial_actuacion_idx on safara.contratos_historial(actuacion_id);
create unique index if not exists ensayos_extraordinarios_fecha_titulo_idx on safara.ensayos_extraordinarios(fecha,lower(btrim(titulo)));
alter table safara.bajas_actuacion enable row level security;
alter table safara.contratos_historial enable row level security;
alter table safara.contratos_documentos enable row level security;
alter table safara.ensayos_extraordinarios enable row level security;
alter table safara.avisos_operativos enable row level security;
revoke all on safara.bajas_actuacion,safara.contratos_historial,safara.contratos_documentos,safara.ensayos_extraordinarios,safara.avisos_operativos from public,anon,authenticated;
insert into safara.ensayos_extraordinarios(titulo,fecha,aviso)
select 'Ensayo previo a la Cabalgata de Reyes', date '2027-01-04',
  'Posible ensayo extraordinario el lunes 4 de enero, previo a la Cabalgata. Hora y lugar pendientes de confirmar. ¡Estad atentos!'
where not exists(select 1 from safara.ensayos_extraordinarios where fecha=date '2027-01-04')
on conflict do nothing;
