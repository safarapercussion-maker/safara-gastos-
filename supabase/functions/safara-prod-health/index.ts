import { createRemoteJWKSet, jwtVerify } from "npm:jose@6.1.3";
import postgres from "npm:postgres@3.4.8";

const issuer = "https://token.actions.githubusercontent.com";
const jwks = createRemoteJWKSet(new URL(issuer + "/.well-known/jwks"));
const repositoryId = "1411980252";
const workflowRef = "safarapercussion-maker/safara-gastos-/.github/workflows/safara-production-health.yml@refs/heads/main";
const response = (ok: boolean, status: number) =>
  Response.json({ ok }, { status, headers: { "Cache-Control": "no-store" } });

Deno.serve(async (req) => {
  if (req.method !== "GET") return response(false, 405);
  const authorization = req.headers.get("authorization") ?? "";
  if (!authorization.startsWith("Bearer ") || authorization.length > 9000) {
    return response(false, 401);
  }

  try {
    const { payload } = await jwtVerify(authorization.slice(7), jwks, {
      issuer,
      audience: "safara-prod-db-health",
      algorithms: ["RS256"],
      requiredClaims: ["exp", "iat", "repository_id", "workflow_ref", "ref"],
      maxTokenAge: "5m",
    });
    if (payload.repository_id !== repositoryId ||
        payload.workflow_ref !== workflowRef ||
        payload.ref !== "refs/heads/main" ||
        !["schedule", "workflow_dispatch", "push"].includes(String(payload.event_name))) {
      return response(false, 403);
    }
  } catch {
    return response(false, 401);
  }

  const url = Deno.env.get("SUPABASE_DB_URL");
  if (!url) return response(false, 503);
  const sql = postgres(url, { prepare: false, max: 1, connect_timeout: 5, idle_timeout: 3 });
  try {
    const rows = await sql`select 1 as listo`;
    return rows[0]?.listo === 1 ? response(true, 200) : response(false, 503);
  } catch {
    return response(false, 503);
  } finally {
    await sql.end({ timeout: 1 }).catch(() => undefined);
  }
});
