create table safara.actuaciones_historicas (
    fecha date not null,
    evento text not null check (length(btrim(evento)) between 1 and 240),
    estado text not null check (estado in ('CONFIRMADA', 'ANULADA')),
    primary key (fecha, evento)
);

alter table safara.actuaciones_historicas enable row level security;

revoke all on table safara.actuaciones_historicas from public, anon, authenticated, service_role;
