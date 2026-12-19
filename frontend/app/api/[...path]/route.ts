// Proxies /api/* to the TraceLens backend so the browser talks to one origin.
// BACKEND_URL is read at request time, so one image works in any deployment.

const BACKEND_URL = () => (process.env.BACKEND_URL ?? "http://127.0.0.1:8000").replace(/\/$/, "");

async function proxy(request: Request, { params }: { params: Promise<{ path: string[] }> }) {
  const { path } = await params;
  const search = new URL(request.url).search;
  const target = `${BACKEND_URL()}/${path.map(encodeURIComponent).join("/")}${search}`;
  try {
    const res = await fetch(target, {
      method: request.method,
      headers: { "Content-Type": request.headers.get("content-type") ?? "application/json" },
      body: request.method === "GET" ? undefined : await request.text(),
      cache: "no-store",
    });
    return new Response(await res.text(), {
      status: res.status,
      headers: { "Content-Type": res.headers.get("content-type") ?? "application/json" },
    });
  } catch {
    return Response.json({ detail: `Can't reach the TraceLens backend at ${BACKEND_URL()}.` }, { status: 502 });
  }
}

export const GET = proxy;
export const POST = proxy;
