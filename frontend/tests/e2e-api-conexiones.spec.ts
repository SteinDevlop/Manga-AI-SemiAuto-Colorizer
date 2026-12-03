import { test, expect } from "@playwright/test";

const API_BASE = process.env.API_BASE_URL ?? "http://127.0.0.1:8000";
const ADMIN_EMAIL = process.env.E2E_ADMIN_EMAIL ?? "admin@manga.local";
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? "Admin12345678";

async function obtenerToken(request: any): Promise<string> {
  const res = await request.post(`${API_BASE}/api/v1/auth/token`, {
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: `username=${encodeURIComponent(ADMIN_EMAIL)}&password=${encodeURIComponent(ADMIN_PASSWORD)}`,
  });
  expect(res.status()).toBe(200);
  const body = await res.json();
  expect(body.access_token).toBeTruthy();
  expect(body.token_type).toBe("bearer");
  expect(typeof body.expires_in).toBe("number");
  return body.access_token;
}

test.describe("Conexión E2E a la API del backend", () => {
  test("GET /health responde 200 con { status: 'ok' } sin autenticación", async ({
    request,
  }) => {
    const res = await request.get(`${API_BASE}/health`);
    expect(res.status()).toBe(200);
    const body = await res.json();
    expect(body).toEqual({ status: "ok" });
  });

  test("POST /api/v1/auth/token devuelve JWT con credenciales válidas", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    expect(token).toMatch(/^[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+\.[A-Za-z0-9-_]+$/);
  });

  test("GET /api/v1/auth/me con Bearer devuelve identidad del usuario", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    const res = await request.get(`${API_BASE}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(res.status()).toBe(200);
    const body = await res.json();
    expect(body.id).toBeTruthy();
    expect(body.email).toBe(ADMIN_EMAIL);
    expect(typeof body.is_admin).toBe("boolean");
  });

  test("endpoints de negocio responden 401 sin token Authorization", async ({
    request,
  }) => {
    const res = await request.get(`${API_BASE}/api/v1/projects`);
    expect(res.status()).toBe(401);
    const body = await res.json();
    expect(body.code).toBeTruthy();
    expect(body.message).toBeTruthy();
    expect(body.request_id).toBeTruthy();
  });

  test("GET /api/v1/projects con Bearer devuelve lista paginada 200", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    const res = await request.get(`${API_BASE}/api/v1/projects`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(res.status()).toBe(200);
    const body = await res.json();
    expect(Array.isArray(body)).toBe(true);
    expect(body).toHaveProperty("total");
    expect(body).toHaveProperty("page");
    expect(body).toHaveProperty("size");
  });

  test("GET /api/v1/metrics con Bearer devuelve métricas 200", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    const res = await request.get(`${API_BASE}/api/v1/metrics`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(res.status()).toBe(200);
    const body = await res.json();
    expect(body).toHaveProperty("total_proyectos");
    expect(body).toHaveProperty("proyectos_por_estado");
    expect(body).toHaveProperty("proyectos_por_etapa");
    expect(body).toHaveProperty("jobs");
    expect(body).toHaveProperty("ultimos_proyectos");
  });

  test("GET /api/v1/models?activo=true con Bearer devuelve listado 200", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    const res = await request.get(`${API_BASE}/api/v1/models?activo=true`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    expect(res.status()).toBe(200);
    const body = await res.json();
    expect(body).toHaveProperty("items");
    expect(body).toHaveProperty("total");
  });

  test("UUID de proyecto inexistente devuelve 404 con envelope {code, message, request_id}", async ({
    request,
  }) => {
    const token = await obtenerToken(request);
    const res = await request.get(
      `${API_BASE}/api/v1/projects/00000000-0000-0000-0000-000000000000`,
      {
        headers: { Authorization: `Bearer ${token}` },
      },
    );
    expect(res.status()).toBe(404);
    const body = await res.json();
    expect(body.code).toBeTruthy();
    expect(body.message).toBeTruthy();
    expect(body.request_id).toBeTruthy();
    expect(res.headers()["x-request-id"]).toBeTruthy();
  });

  test("cuerpo inválido en transición de etapa devuelve 400/422 con envelope", async ({
    request,
  }) => {
    const token = await obtenerToken(request);

    // Crear un proyecto para tener un ID real
    const createRes = await request.post(`${API_BASE}/api/v1/projects`, {
      headers: {
        Authorization: `Bearer ${token}`,
        "Content-Type": "application/json",
      },
      body: JSON.stringify({
        nombre: "E2E Connections Test",
        processing_mode: "fast",
      }),
    });
    expect(createRes.status()).toBe(201);
    const project = await createRes.json();
    const projectId = project.id;

    const res = await request.patch(
      `${API_BASE}/api/v1/projects/${projectId}/stage`,
      {
        headers: {
          Authorization: `Bearer ${token}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ action: "invalido", stage: "upload" }),
      },
    );
    expect([400, 422]).toContain(res.status());
    const body = await res.json();
    expect(body.code).toBeTruthy();
    expect(body.message).toBeTruthy();
    expect(body.request_id).toBeTruthy();
  });
});
