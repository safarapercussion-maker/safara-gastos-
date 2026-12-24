-- Amplía solamente los tipos de la cola de correo; no altera votos, cuentas ni actuaciones.
set local lock_timeout = '2s';
alter table safara.avisos_operativos
  drop constraint avisos_operativos_tipo_check,
  add constraint avisos_operativos_tipo_check
    check (tipo in ('semanal','extraordinario','calendario','contrato','bolo_nuevo','recordatorio_bolos'));
