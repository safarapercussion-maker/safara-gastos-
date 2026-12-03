set local lock_timeout = '2s';

alter table safara.actuaciones
  add column if not exists ropa_actuacion jsonb;
