set local lock_timeout = '2s';
alter table safara.solicitudes_alta
  drop constraint solicitudes_alta_check,
  add constraint solicitudes_alta_aprobacion_valida
    check (
      aprobado_en is null
      or correo_verificado_en is not null
      or (nombre_clave is not null and activado_en is not null)
    );
