set local lock_timeout = '2s';

alter table safara.actuaciones
  add column if not exists importe numeric(12,2) check (importe >= 0);

alter table safara.actuaciones_historicas
  add column if not exists importe numeric(12,2) check (importe >= 0);
